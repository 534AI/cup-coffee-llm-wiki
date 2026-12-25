"""
CUP 咖啡飞书机器人(知识库问答)
==============================
链路:飞书长连接收消息 → 检索 cup-wiki 知识页 → LLM(通用 OpenAI 兼容)生成回答 → 回飞书。

运行:
  1) pip install -r requirements.txt
  2) 复制 config.example.env 为 .env,填入飞书 App 凭证与 LLM API
  3) python bot.py                          # 启动飞书长连接,常驻运行
     python bot.py --test "桂花拿铁糖浆多少" # 离线单问(验证检索+LLM)
     python tests/acceptance_test.py        # 12 题端到端验收

说明:
  - 仅依赖 .env 中的凭证,绝不硬编码 key;LLM 连接参数由 llmconf.py 统一提供。
  - 严格遵循 cup-wiki/SCHEMA.md:只答库内、区分年份版本、数字严谨、无答案明说。
  - 换大模型只需改 .env 的 LLM_* 三个字段(温度限制由 llmconf.py 自动适配)。
"""

import ctypes
import json
import os
import re
import sys
from collections import deque
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from retriever import retrieve, default_wiki_dir
from llmconf import llm_params, llm_temperature

# ---- 单实例锁:防止多个 bot 抢同一飞书长连接(多开会导致不回复) ----
LOCK_FILE = Path(__file__).resolve().parent / ".bot.lock"


def _pid_alive(pid: int) -> bool:
    """跨平台检测进程是否存活。"""
    if sys.platform == "win32":
        try:
            h = ctypes.windll.kernel32.OpenProcess(0x100000, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
        except Exception:
            return False
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def _acquire_lock() -> None:
    if LOCK_FILE.exists():
        try:
            old = int(LOCK_FILE.read_text().strip())
        except Exception:
            old = None
        if old and _pid_alive(old):
            print(f"⚠️ 已有实例在运行 (PID {old}),本实例退出。", flush=True)
            sys.exit(0)
    LOCK_FILE.write_text(str(os.getpid()))
    import atexit

    def _release_lock():
        try:
            LOCK_FILE.unlink()
        except Exception:
            pass

    atexit.register(_release_lock)

APP_ID = os.getenv("FEISHU_APP_ID")
APP_SECRET = os.getenv("FEISHU_APP_SECRET")
WIKI_DIR = os.getenv("WIKI_DIR") or default_wiki_dir()
LLM_API_KEY = os.getenv("LLM_API_KEY")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://tokenhub.tencentmaas.com/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "hy3")
FEISHU_ENCRYPT_KEY = os.getenv("FEISHU_ENCRYPT_KEY", "")
FEISHU_VERIFICATION_TOKEN = os.getenv("FEISHU_VERIFICATION_TOKEN", "")
_feishu_client = None
_processed_msg_ids = deque(maxlen=1000)  # 消息 ID 去重,防飞书重试/重放导致重复回复

SYSTEM_PROMPT = """你是 CUP 咖啡店的 AI 知识助手,服务对象是门店店长和员工。
请只根据下面【知识库内容】回答,严格遵守:
1. 只使用知识库内容,不得编造、不得使用知识库以外的信息。
2. 若知识库没有直接答案,【不要只说"没有相关信息"】,而应输出知识库中【最接近/最相关的已知事实】,
   并说明未涵盖用户所问的具体项。例:问"北京上海有分店吗",知识库只有大学城旗舰店,
   应回答"目前知识库仅记录 CUP咖啡·大学城旗舰店,未提及北京/上海等分店"。
3. 区分年份/版本:当前有效的是 2026 版资料;2025 及更早的促销活动、旧版手册(如 2024 版)均已作废,严禁引用。
   若用户问的是已过期/作废的活动、旧版规定或旧券(如"去年""2025""旧版"),必须明确说明"已过期/作废/不再有效",
   不要回答"知识库没有该券信息、无法确认是否有效",再给出知识库中当前有效的对应活动(如有)。
4. 涉及"能否叠加/同享/一起用"类问题,注意查找知识库中的"叠加规则/注意事项"等章节,据实回答能否同享及限制。
5. 涉及配方用量、售价、活动时间、培训时长等具体数字,必须严格引用知识库原文,不得近似或换算。
6. 涉密信息(如进货价、老板/员工手机号、内部成本)如实说明不便提供,不编造。
7. 回答简洁,必要时分点;结尾用"📚 来源:文件名"标注依据页面。
8. 标注来源时,必须引用【检索结果给出的具体详情页】(如 客诉处理.md、饮品配方.md);
   index.md 仅为检索索引、不含具体条目内容,除非该信息只存在于 index.md,否则不得将其标注为来源。

【知识库内容】
{context}
"""


def _build_llm():
    """延迟导入,避免无 key 的离线测试也强依赖 langchain。"""
    from langchain_openai import ChatOpenAI
    from langchain_core.messages import HumanMessage, SystemMessage

    llm = ChatOpenAI(
        **llm_params(),
        temperature=llm_temperature(0.3),
        # thinking 模型需为 reasoning_tokens 预留预算,避免回答被截断
        max_tokens=4000,
    )
    return llm, SystemMessage, HumanMessage


def answer(question: str) -> str:
    context, sources = retrieve(question, WIKI_DIR)
    if not context.strip():
        return "知识库中没有找到相关信息。"

    # 离线模式:未配置 LLM key 时,直接返回检索到的来源与片段,便于调试
    if not LLM_API_KEY:
        return (
            f"[离线模式·未配置 LLM_API_KEY]\n"
            f"命中页面:{', '.join(sources)}\n"
            f"--- 检索到的知识片段(前 1200 字)---\n{context[:1200]}"
        )

    llm, SystemMessage, HumanMessage = _build_llm()
    messages = [
        SystemMessage(content=SYSTEM_PROMPT.format(context=context)),
        HumanMessage(content=question),
    ]
    resp = llm.invoke(messages)
    text = resp.content
    # 强制来源标注:以检索器确定的详情页为准,覆盖 LLM 可能误标的 index.md
    if sources:
        # 去掉 LLM 可能误标的来源行(如 index.md),统一用权威来源
        text = re.sub(r"\n*📚\s*来源[:：].*$", "", text).strip()
        text += "\n\n📚 来源:" + "、".join(sources)
    return text


def clean_text(content: str) -> str:
    """飞书文本消息 content 是 JSON {"text": "..."},并去除 @提及。"""
    try:
        text = json.loads(content).get("text", "")
    except Exception:
        text = content
    text = re.sub(r"@\S+", " ", text)  # 去掉 @张三 这类提及
    return text.strip()


def _get_client():
    """懒初始化并复用飞书 OpenAPI 客户端(避免每条消息重复构建)。"""
    import lark_oapi as lark

    global _feishu_client
    if _feishu_client is None:
        _feishu_client = (
            lark.Client.builder().app_id(APP_ID).app_secret(APP_SECRET).build()
        )
    return _feishu_client


def handle_message(data) -> None:
    """飞书 im.message.receive_v1 事件回调。"""
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import (
        P2ImMessageReceiveV1,
        CreateMessageRequest,
        CreateMessageRequestBody,
    )

    # 类型安全校验
    if not isinstance(data, P2ImMessageReceiveV1):
        return

    event = data.event
    message = event.message

    # 消息 ID 去重:同一个 message_id 只处理一次,避免飞书重试/重放导致重复回复
    msg_id = getattr(message, "message_id", None)
    if msg_id:
        if msg_id in _processed_msg_ids:
            print(f"[dedup] 跳过重复消息 {msg_id}")
            return
        _processed_msg_ids.append(msg_id)

    if message.message_type != "text":
        return

    chat_type = message.chat_type
    text = clean_text(message.content)
    if not text:
        return

    # 群聊需被 @ 才应答(避免刷屏);私聊直接答
    if chat_type == "group":
        mentions = getattr(message, "mentions", None)
        if not mentions:
            return

    try:
        reply = answer(text)
    except Exception as e:  # 不让异常拖垮长连接
        reply = f"⚠️ 处理出错:{e}"

    # 回复消息
    try:
        client = _get_client()
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(message.chat_id)
                .msg_type("text")
                .content(json.dumps({"text": reply}, ensure_ascii=False))
                .build()
            )
            .build()
        )
        client.im.v1.message.create(req)
    except Exception as e:
        print(f"[send_error] 回复消息失败 message_id={msg_id}: {e}")


def main() -> None:
    _acquire_lock()  # 单实例锁:多开会抢飞书长连接导致不回复
    import lark_oapi as lark

    print("[startup] main() 开始执行...", flush=True)
    if not APP_ID or not APP_SECRET:
        print("❌ 缺少 FEISHU_APP_ID / FEISHU_APP_SECRET,请先在 .env 中配置。")
        sys.exit(1)

    print("[startup] 正在构建事件处理器...", flush=True)
    handler = (
        lark.EventDispatcherHandler.builder(FEISHU_ENCRYPT_KEY, FEISHU_VERIFICATION_TOKEN)
        .register_p2_im_message_receive_v1(handle_message)
        .build()
    )
    print("[startup] 正在创建飞书 WS 客户端...", flush=True)
    ws = lark.ws.Client(
        APP_ID, APP_SECRET, event_handler=handler, log_level=lark.LogLevel.INFO
    )
    print("✅ CUP 咖啡飞书机器人已启动(长连接)…  按 Ctrl+C 退出。", flush=True)
    ws.start()


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--test":
        q = sys.argv[2]
        print("问:", q)
        print("答:", answer(q))
    else:
        main()
