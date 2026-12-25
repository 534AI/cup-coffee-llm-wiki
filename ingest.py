"""
CUP 咖啡知识库动态入库(llm wiki 编译,增量更新)
============================================
扫描 raw/ 全部文件 → 调 LLM 逐条判定(留/扔 + 理由 + 归类 + 干净文本)
→ 增量写入 wiki/<分类>.md 详情页;双链索引 wiki/index.md 由 build_index.py 生成。

【增量更新机制】(对应已确认方案)
- 不删除 wiki/ 下任何文件,手动加进详情页的内容不会被清空。
- 每份 raw 文件的 LLM 结果按 {mtime, items} 缓存在 .ingest_cache/<文件>.json;
  只有 mtime 变更的 raw 文件才重新调 LLM,其余直接复用缓存(省额度)。
- 每条自动生成的条目在 md 内嵌隐藏标记 <!-- src:RAWFILE -->,
  增量写盘时只删除"同一 src 的旧条目"、插入新条目,其他来源/手动条目原样保留。
- wiki/ 下某分类 md 只有"被本次变更文件涉及"时才被重写,其余文件完全不动。

运行:  python ingest.py
依赖:  pip install -r requirements.txt(.env 中需 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL)
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from dotenv import load_dotenv

load_dotenv()

import build_index  # 入库后由其重建带双链的 wiki/index.md
from langchain_openai import ChatOpenAI

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "raw"
WIKI = ROOT / "wiki"
LOG = ROOT / "ingest_log.md"
CACHE = ROOT / ".ingest_cache"  # 每份文件的 LLM 结果缓存 {mtime, items}

LLM_API_KEY = os.getenv("LLM_API_KEY")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://tokenhub.tencentmaas.com/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "hy3")

# 匹配 md 条目里的隐藏标记
_RE_SRC = re.compile(r"<!--\s*src:([^\s]*?)\s*-->")
_RE_SUM = re.compile(r"<!--\s*summary:(.*?)\s*-->", re.DOTALL)

SYSTEM_PROMPT = """你是 CUP 咖啡门店知识库的"入库审核与编译员"。
我会给你一份原始资料(可能是员工手册/配方/促销/客诉/FAQ/排班/采购单/截图文字等任意形式),请你:
1) 把其中有价值、可对外(面向门店店长/员工日常问答)的内容,拆成若干"条目";
2) 对每条判断:是否纳入知识库(include)、归类(category)、标题(title)、一句话摘要(summary)、干净正文(clean_content);
3) 剔除以下内容(include=false,并在 reason 说明原因):
   - 旧版本:如"2024版员工手册"与现行"2026版"冲突,只保留最新版;
   - 重复内容:与已给内容重复的,只保留一份;
   - 无关信息:与门店运营/顾客服务无关的;
   - 错误数据:与权威版本冲突的测试/笔误数据(例:桂花拿铁糖浆应以2026版"10ml"为准,"15ml"为错误测试数据;培训应以"40小时"为准,旧版"20小时"作废;促销应以2026年为准,2025年及更早的已作废);
   - 涉密内部信息:供应商联系方式、内部采购价格、财务数据等不应让员工问答暴露的;
4) 提取 clean_content 时,必须【原样保留】所有具体数字、名称、时间、用量、金额,不得近似、不得改写、不得"纠正"成你自己的知识;
5) 若一份资料包含多个主题,请拆成多条(分别归类)。

分类 category 建议使用:员工手册 / 饮品配方 / 促销活动 / 客诉处理 / 门店FAQ / 设备维护 / 其他;若以上都不贴切,可自行创建更合适的新分类(中文)。

clean_content 请精炼,单条不超过150字,只保留关键事实(数字/名称/时间/用量务必原样保留),不要逐字全录冗余叙述。
只输出一个 JSON 数组,不要任何解释文字、不要代码块标记。每条格式:
{"include": true, "reason": "为何纳入或剔除", "category": "分类名", "title": "条目标题", "summary": "一句话摘要", "clean_content": "干净正文,剔除项留空字符串"}
"""


def _build_llm():
    return ChatOpenAI(
        model=LLM_MODEL,
        api_key=LLM_API_KEY,
        base_url=LLM_BASE_URL,
        temperature=1,
        max_tokens=4000,
        request_timeout=90,
        max_retries=3,
    )


def _extract_json(text: str):
    """从 LLM 返回中稳健解析出 JSON(可能是数组或含 items 的对象)。"""
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    start = s.find("[")
    end = s.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(s[start : end + 1])
        except Exception:
            pass
    try:
        obj = json.loads(s)
        if isinstance(obj, dict) and "items" in obj:
            return obj["items"]
        if isinstance(obj, dict):
            return [obj]
    except Exception:
        pass
    return None


def _chunk(text: str, size: int = 900, overlap: int = 80):
    if len(text) <= size:
        return [text]
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return chunks


def _safe_filename(category: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", category).strip()
    name = name or "其他"
    return f"{name}.md"


# ----------------------------------------------------------------------------
# md 解析 / 渲染(带 src / summary 隐藏标记)
# ----------------------------------------------------------------------------

def _parse_category_md(path: Path) -> list:
    """把分类详情 md 解析为条目列表:[{title, summary, content, src}]。
    手动条目(无标记)src=None、summary=''、content 原样保留。"""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    entries = []
    cur = None
    for ln in text.splitlines():
        if ln.startswith("## ") and not ln.startswith("### "):
            if cur:
                entries.append(cur)
            cur = {"title": ln[3:].strip(), "summary": "", "content": [], "src": None}
        elif cur is not None:
            m = _RE_SRC.search(ln)
            if m:
                cur["src"] = m.group(1)
                continue
            m2 = _RE_SUM.search(ln)
            if m2:
                cur["summary"] = m2.group(1).strip()
                continue
            cur["content"].append(ln)
    if cur:
        entries.append(cur)
    for e in entries:
        c = e["content"]
        while c and c[0].strip() == "":
            c.pop(0)
        while c and c[-1].strip() == "":
            c.pop()
        e["content"] = "\n".join(c).strip()
    return entries


def _render_category_md(cat: str, entries: list) -> str:
    lines = [f"# {cat}", "", "> 由 ingest.py 自动编译,来源:raw/ 中若干资料。", ""]
    for e in entries:
        lines.append(f"## {e['title']}")
        if e.get("src"):
            lines.append(f"<!-- src:{e['src']} -->")
        if e.get("summary"):
            lines.append(f"<!-- summary:{e['summary']} -->")
        lines.append("")
        if e.get("content"):
            lines.append(e["content"])
        lines.append("")
    return "\n".join(lines)


def _load_all_titles() -> set:
    """种子:扫描现有所有分类 md,返回 {(category, title)} 用于跨文件去重。"""
    seen = set()
    if not WIKI.exists():
        return seen
    for f in WIKI.glob("*.md"):
        if f.name in {"index.md", "_index_override.json", ".index_state.json", ".index_parse_cache.json"}:
            continue
        cat = f.stem
        for e in _parse_category_md(f):
            seen.add((cat, e["title"]))
    return seen


def _needs_migration() -> bool:
    """是否存在旧版(纯列表)缓存,需要一次性迁移。迁移后缓存变 dict,此函数返回 False。"""
    if not CACHE.exists():
        return False
    for cf in CACHE.glob("*.json"):
        try:
            d = json.loads(cf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(d, list):
            return True
    return False


def _rebuild_from_cache() -> None:
    """一次性迁移(仅当存在旧版列表缓存时运行,幂等):
    用缓存里的 items 重新生成所有分类 md(每条带 <!-- src --> 标记),
    并把缓存升级为 {mtime, items} 格式。不调 LLM,不依赖旧 md 标题匹配。
    运行一次后缓存全为 dict 格式,本函数不再触发,后续手动编辑亦不会被冲掉。"""
    if not CACHE.exists():
        return
    by_cat = {}  # cat -> [(fname, item)]
    for cf in CACHE.glob("*.json"):
        try:
            data = json.loads(cf.read_text(encoding="utf-8"))
        except Exception:
            continue
        items = data if isinstance(data, list) else data.get("items", [])
        fname = cf.stem  # 缓存文件名即 raw 文件名
        # 升级该缓存为 dict 格式(带 mtime),避免下次仍被当旧版
        cur_mtime = None
        try:
            cur_mtime = (RAW / fname).stat().st_mtime
        except Exception:
            pass
        try:
            cf.write_text(
                json.dumps({"mtime": cur_mtime, "items": items}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
        for it in items:
            if isinstance(it, dict) and it.get("include") and it.get("clean_content", "").strip():
                by_cat.setdefault(it["category"], []).append((fname, it))
    # 渲染每个分类 md(按 (fname,title) 去重)
    for cat, src_items in by_cat.items():
        fp = WIKI / _safe_filename(cat)
        seen = set()
        entries = []
        for fname, it in src_items:
            key = (fname, it["title"])
            if key in seen:
                continue
            seen.add(key)
            entries.append(
                {
                    "title": it["title"],
                    "summary": it.get("summary", ""),
                    "content": it["clean_content"].strip(),
                    "src": fname,
                }
            )
        fp.write_text(_render_category_md(cat, entries), encoding="utf-8")
    print("  🔧 迁移完成:已从缓存重建 md(带来源标记)并升级缓存格式。", flush=True)


# ----------------------------------------------------------------------------
# 单文件处理(带 mtime 变更检测)
# ----------------------------------------------------------------------------

def process_file(llm, path: Path):
    """处理单个原始文件。
    返回 (items, changed, old_categories):
      - changed=False 表示 mtime 未变、直接复用缓存(本次无需改写 md);
      - 旧版缓存(纯列表)会被复用其 items 但标记 changed=True 以触发 md 重标。
    """
    fname = path.name
    cache_file = CACHE / f"{fname}.json"
    cur_mtime = None
    try:
        cur_mtime = path.stat().st_mtime
    except Exception:
        pass

    old_cats = set()
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            cached = None
        if isinstance(cached, dict):
            if cached.get("mtime") == cur_mtime and cur_mtime is not None:
                print(f"  ↪️ {fname} mtime 未变,跳过 LLM 调用", flush=True)
                return cached.get("items", []), False, old_cats
            # dict 但 mtime 不一致 → 记录旧分类用于增量移除
            old_cats = {
                it.get("category")
                for it in cached.get("items", [])
                if isinstance(it, dict) and it.get("include")
            }
        elif isinstance(cached, list):
            # 旧版缓存:items 可用,但无 mtime → 升级为 dict 格式并复用 items、免 LLM
            try:
                CACHE.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(
                    json.dumps({"mtime": cur_mtime, "items": cached}, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception:
                pass
            print(f"  ↪️ {fname} 旧版缓存,升级格式并复用 items 免 LLM", flush=True)
            return cached, True, old_cats

    # 需要真正调 LLM
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        print(f"  ⚠️ {fname} 读取失败: {e}", flush=True)
        return [], True, old_cats
    if not text.strip():
        print(f"  ⚠️ {fname} 空文件,跳过", flush=True)
        return [], True, old_cats

    items = []
    any_fail = False
    chunks = _chunk(text)
    for i, chunk in enumerate(chunks):
        print(f"    · {fname} 第{i+1}/{len(chunks)}段 调用 LLM...", flush=True)
        prompt = (
            f"【原始资料文件名】{fname}"
            + (f"（第{i+1}段）" if i else "")
            + f"\n\n【内容】\n{chunk}"
        )
        try:
            resp = llm.invoke(
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ]
            )
            data = _extract_json(resp.content)
        except Exception as e:
            print(f"  ⚠️ {fname} 第{i+1}段调用失败/超时: {e}", flush=True)
            data = None
        if not data or not isinstance(data, list):
            print(f"  ⚠️ {fname} 第{i+1}段未解析到有效条目,跳过该段", flush=True)
            any_fail = True
            continue
        for it in data:
            if not isinstance(it, dict):
                continue
            it.setdefault("include", False)
            it.setdefault("reason", "")
            it.setdefault("category", "其他")
            it.setdefault("title", fname)
            it.setdefault("summary", "")
            it.setdefault("clean_content", "")
            items.append(it)

    if not any_fail:
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(
                json.dumps({"mtime": cur_mtime, "items": items}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
    return items, True, old_cats


# ----------------------------------------------------------------------------
# 增量写盘:只改"被本次变更文件涉及"的分类 md
# ----------------------------------------------------------------------------

def _merge_file_into_wiki(fname: str, items: list, affected_cats: set, seen: set) -> None:
    new_by_cat = {}
    for it in items:
        if it.get("include") and it.get("clean_content", "").strip():
            new_by_cat.setdefault(it["category"], []).append(it)

    for cat in affected_cats:
        fp = WIKI / _safe_filename(cat)
        existing = _parse_category_md(fp) if fp.exists() else []
        # 1) 删除同一 src 的旧条目
        existing = [e for e in existing if e.get("src") != fname]
        # 2) 插入本文件的新条目(去重)
        if cat in new_by_cat:
            cur_titles = {e["title"] for e in existing}
            for it in new_by_cat[cat]:
                t = it["title"]
                if t in cur_titles or (cat, t) in seen:
                    continue
                existing.append(
                    {
                        "title": t,
                        "summary": it.get("summary", ""),
                        "content": it["clean_content"].strip(),
                        "src": fname,
                    }
                )
                cur_titles.add(t)
                seen.add((cat, t))
        # 3) 写回:空了就删文件,否则覆盖该分类 md
        if existing:
            fp.write_text(_render_category_md(cat, existing), encoding="utf-8")
        elif fp.exists():
            try:
                fp.unlink()
            except Exception:
                fp.write_text(_render_category_md(cat, []), encoding="utf-8")


def _write_audit(audit: list) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    log = [
        f"# 入库审计日志",
        "",
        f"生成时间:{now}",
        f"本次处理原始资料:{len(audit)} 份(仅记录 mtime 变更/新增的文件)",
        "",
        "## 逐份记录",
        "",
    ]
    inc_total = exc_total = 0
    for fname, inc, exc in audit:
        log.append(f"### {fname}")
        if inc:
            for it in inc:
                inc_total += 1
                log.append(f"- [纳入] 【{it['category']}】{it['title']} — {it['reason']}")
        if exc:
            for it in exc:
                exc_total += 1
                log.append(f"- [剔除] {it['reason']}")
        if not inc and not exc:
            log.append("- (无有效条目)")
        log.append("")
    log.append("## 统计")
    log.append(f"- 纳入:{inc_total} 条")
    log.append(f"- 剔除:{exc_total} 条")
    LOG.write_text("\n".join(log), encoding="utf-8")


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------

def main() -> None:
    if not LLM_API_KEY:
        print("❌ 缺少 LLM_API_KEY,请在 .env 中配置(详见 config.example.env)。")
        return
    if not RAW.exists():
        print(f"❌ 未找到 raw/ 目录:{RAW}")
        return

    llm = _build_llm()
    print("✅ 开始增量入库,扫描 raw/ ...", flush=True)
    print("   (已处理文件按 mtime 缓存于 .ingest_cache/;改了源文件才会重新调 LLM)", flush=True)

    # 一次性迁移:仅当存在旧版列表缓存时,从缓存重建 md 并升级缓存格式
    if _needs_migration():
        _rebuild_from_cache()
    # 种子去重集合
    seen = _load_all_titles()
    WIKI.mkdir(parents=True, exist_ok=True)

    raw_files = [p for p in sorted(RAW.iterdir()) if p.is_file()]
    print(f"  🚀 扫描 {len(raw_files)} 份文件,仅 mtime 变更者触发 LLM...", flush=True)

    audit = []
    with ThreadPoolExecutor(max_workers=1) as ex:
        futures = {ex.submit(process_file, llm, p): p for p in raw_files}
        for fut in as_completed(futures):
            path = futures[fut]
            fname = path.name
            try:
                items, changed, old_cats = fut.result()
            except Exception as e:
                print(f"  ⚠️ {fname} 处理异常: {e}", flush=True)
                continue
            if not changed:
                continue  # mtime 未变,md 已反映,无需改写
            new_cats = {
                it.get("category")
                for it in items
                if isinstance(it, dict) and it.get("include")
            }
            affected = old_cats | new_cats
            file_included = [
                it for it in items
                if it.get("include") and it.get("clean_content", "").strip()
            ]
            file_excluded = [
                it for it in items
                if not (it.get("include") and it.get("clean_content", "").strip())
            ]
            audit.append((fname, file_included, file_excluded))
            _merge_file_into_wiki(fname, items, affected, seen)
            print(f"  ✅ {fname} 增量更新完成({len(file_included)} 条纳入)", flush=True)

    # 双链索引增量刷新(内部按 mtime 复用解析缓存)
    try:
        build_index.build()
    except Exception as e:
        print(f"  ⚠️ build_index 重建索引失败: {e}", flush=True)

    _write_audit(audit)
    print(f"\n🎉 入库完成(增量)。本次变更 {len(audit)} 份文件。", flush=True)
    print(f"   审计日志:{LOG}", flush=True)


if __name__ == "__main__":
    main()
