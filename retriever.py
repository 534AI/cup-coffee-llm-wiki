"""
CUP 咖啡知识库检索模块(两阶段:关键词预筛 + LLM 条目选择器)
===============================================================
职责:根据员工提问,从 cup-wiki/wiki/index.md 的双链条目中,
选出最相关的详情页章节,拼成 context 交给 LLM 组织回答。

设计要点(动态 + 防"来源全是 index.md"缺陷):
- index.md 只作【检索入口】,每条用 `[[详情页.md#slug]]` 双链钉到具体章节。
- 检索器【读】已写死的双链,绝不在查询时把摘要模糊匹配到错误章节。
- 两阶段:
    阶段1 关键词预筛候选(快、省 token);
    阶段2 小 LLM 调用做条目选择器,抗同义改写、消歧义(可返回 top-2)。
- context 只含【详情页章节原文】,不含 index.md 内容;
  sources 只返回详情页文件名(永远不含 index.md),从源头杜绝误标来源。
- 不引入向量库,部署简单;对门店级知识库足够且可控。
"""

import os
import re
from pathlib import Path

from wikiutil import parse_index, assemble, slugify
import build_index  # ensure_fresh() / build()


def default_wiki_dir() -> str:
    # 本文件位于 cup-wiki/ 根, wiki/ 为其子目录
    return str(Path(__file__).resolve().parent / "wiki")


def load_wiki(wiki_dir: str) -> dict:
    pages = {}
    d = Path(wiki_dir)
    if d.exists():
        for f in os.listdir(wiki_dir):
            if f.endswith(".md"):
                pages[f] = (d / f).read_text(encoding="utf-8")
    return pages


# ---------- 阶段1:关键词预筛 ----------

# 近义词扩展:弥补"分店/店铺"与"门店"、"券"与"优惠券"等关键词不匹配问题。
# 仅用于关键词打分召回,LLM 选择器仍按原问题做语义判断,互不干扰。
_SYNONYMS = [
    ("分店", "门店"), ("店铺", "门店"), ("店面", "门店"),
    ("在哪", "门店"), ("哪里有", "门店"), ("地址", "门店"), ("位置", "门店"),
    ("券", "优惠券"), ("旧活动", "过期活动"), ("太慢", "等太久"), ("久等", "等太久"),
]


def _expand(text: str) -> str:
    for a, b in _SYNONYMS:
        text = text.replace(a, b)
    return text


def _ngrams(text: str, n_min: int = 2, n_max: int = 4):
    """中文无空格,生成 2~4 字连续片段集合作为匹配特征。"""
    text = re.sub(r"\s+", "", text)
    grams = set()
    n_max = min(n_max, len(text))
    for n in range(n_min, n_max + 1):
        for i in range(len(text) - n + 1):
            grams.add(text[i : i + n])
    return grams


def _score_entry(question: str, summary: str) -> int:
    qg = _ngrams(question)
    score = 0
    blob = summary.lower()
    for g in qg:
        c = blob.count(g.lower())
        if c:
            score += c * len(g)  # 长 gram 权重更高
    return score


# ---------- 阶段2:LLM 条目选择器 ----------

def _llm_select(question: str, candidates: list) -> list:
    """用小 LLM 调用从候选条目里挑最相关的 [[链接]](可 top-2)。无 key 返回 []。

    注意:候选应为【全部条目,按关键词相关度排序】(不截断到 6),
    这样即使某条目关键词得分为 0,LLM 也能凭语义把它选出来,召回更稳。
    """
    key = os.getenv("LLM_API_KEY")
    if not key:
        return []
    try:
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import HumanMessage, SystemMessage
        from llmconf import llm_params, llm_temperature

        llm = ChatOpenAI(
            **llm_params(),
            temperature=llm_temperature(0),
            # thinking 模型会先消耗 reasoning_tokens,预算太小会导致 content 为空
            max_tokens=1000,
        )
        # 候选可能较多(几十~上百),给出编号便于 LLM 引用
        cand_text = "\n".join(
            f"{i+1}. {c['summary']} [[{c['page']}#{c['slug']}]]"
            for i, c in enumerate(candidates)
        )
        sys = (
            "你是知识库检索选择器。下面是知识库的全部候选条目(已按相关度排序,含双链)。"
            "用户可能用口语、同义改写或只描述现象(如'太苦''等太久')来提问。"
            "请凭【语义】判断与用户意图最相关的 1~3 条,只回复其 [[双链]],每行一个,不要任何解释。"
            "若都不相关,只回复:无"
        )
        user = f"用户问题:{question}\n\n候选条目:\n{cand_text}"
        resp = llm.invoke(
            [SystemMessage(content=sys), HumanMessage(content=user)]
        )
        picks = []
        for line in resp.content.splitlines():
            m = re.search(r"\[\[([^\]]+?)\]\]", line)
            if m:
                picks.append(m.group(1).strip())
        return picks
    except Exception as e:
        print(f"[retriever] LLM 选择失败,回退关键词:{e}", flush=True)
        return []


def _match_entry(pick: str, candidates: list):
    """把 LLM 返回的 'page#slug' 模糊匹配回候选条目。

    LLM 可能返回带标点的原文(如 '客诉场景一：咖啡太苦/口味不满意')而非归一化 slug,
    这里先 slugify 再匹配;仍不匹配则退化为'页面+子串包含'匹配,提升鲁棒性。
    """
    page, _, slug = pick.partition("#")
    page, slug = page.strip(), slugify(slug)
    for e in candidates:
        if e["page"] == page and e["slug"] == slug:
            return e
    # 模糊:同页面且 slug 互为子串(应对 LLM 返回近似 slug)
    for e in candidates:
        if e["page"] == page and (slug in e["slug"] or e["slug"] in slug):
            return e
    return None


# ---------- 主入口 ----------

def retrieve(question: str, wiki_dir: str | None = None, top_n: int = 3):
    """
    返回 (context: str, sources: list[str])
    context 用于喂给 LLM;sources 是命中的【详情页】文件名,便于标注来源。
    """
    wiki_dir = wiki_dir or default_wiki_dir()
    # 按需 + mtime 自检:详情页有变动则自动重建双链索引(无常驻进程)
    build_index.ensure_fresh(wiki_dir)

    entries = parse_index(Path(wiki_dir) / "index.md")
    if not entries:
        return "", []

    # 阶段1:关键词预筛 + 排序(用于排序候选顺序 & 兜底,不截断召回)
    q_exp = _expand(question)  # 近义词扩展,提升召回(不影响 LLM 语义选择)
    scored = []
    for e in entries:
        scored.append((_score_entry(q_exp, e["summary"]), e))
    scored.sort(key=lambda x: x[0], reverse=True)
    # 候选 = 全部条目,按关键词相关度排序(让最相关排前面,辅助 LLM 选择)
    candidates = [e for _, e in scored]

    # 阶段2:LLM 选择器(在【全部候选】里做语义选择,抗同义改写/口语化)
    picks = _llm_select(question, candidates)
    chosen = []
    if picks:
        for p in picks:
            e = _match_entry(p, candidates)
            if e and e not in chosen:
                chosen.append(e)
    if not chosen:
        # 兜底:关键词得分>0 的前 top_n;若全 0 分,取排序后前 top_n
        fb = [e for s, e in scored if s > 0][:top_n] or [e for _, e in scored[:top_n]]
        chosen = fb
    else:
        # 在 LLM 选中之外,再并入关键词相关度最高的若干条,
        # 避免漏掉同义/并列章节(如"叠加规则""门店档案")。
        extra = [e for s, e in scored if s > 0][:3]
        for e in extra:
            if e not in chosen:
                chosen.append(e)

    # 组装 context(章节原文) + sources(详情页)
    context, sources = assemble(chosen, wiki_dir)
    return context, sources


if __name__ == "__main__":
    import sys

    # 离线测试可加载 .env(若未配置 key,则只用关键词阶段)
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        pass

    q = sys.argv[1] if len(sys.argv) > 1 else "桂花拿铁糖浆多少"
    ctx, src = retrieve(q)
    print("命中页面:", src)
    print("context 长度:", len(ctx), "字符")
    print("---- context 预览 ----")
    print(ctx[:1500])
