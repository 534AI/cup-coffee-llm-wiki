"""
CUP 咖啡 wiki 共享工具(纯标准库,零依赖)
==========================================
供 build_index.py(生成双链索引) 与 retriever.py(检索) 共用,
保证「锚点归一化」与「章节抽取」两端逻辑一致。

核心概念:
- slug:标题归一化后的锚点(只留中英数字、去标点空格),用于双链与章节匹配。
- 双链:index.md 中形如 `[[详情页.md#slug]]`,把索引条目钉到详情页具体章节。
"""

import re
from pathlib import Path

# 只保留 CJK、数字、字母;其余标点/空格/符号全部去掉,再转小写。
_SLUG_KEEP = re.compile(r"[^一-鿿0-9a-zA-Z]+")


def slugify(heading: str) -> str:
    """把任意 ## 标题归一化为稳定锚点 slug。

    例:'【客诉1】咖啡太苦' -> '客诉1咖啡太苦'
    归一化保证:标题里加 【】、空格、特殊符都不会让双链断连。
    """
    s = heading.strip()
    s = _SLUG_KEEP.sub("", s)
    return s.lower()


def parse_index(path) -> list:
    """解析 index.md 的 `- ... [[page#slug]]` 条目。

    返回:[{"summary": 摘要文本, "page": 详情页文件名, "slug": 锚点, "raw": 原始行}]
    只解析带双链的条目(没有双链的索引行会被忽略)。
    """
    p = Path(path)
    entries = []
    if not p.exists():
        return entries
    txt = p.read_text(encoding="utf-8")
    link_re = re.compile(r"\[\[([^\]]+?)\]\]")
    for line in txt.splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        m = link_re.search(line)
        if not m:
            continue
        target = m.group(1).strip()  # page#slug 或 page
        if "#" in target:
            page, slug = target.split("#", 1)
        else:
            page, slug = target, ""
        page = page.strip()
        slug = slugify(slug)
        # 摘要 = '- ' 之后、双链之前的部分,去掉尾部冒号/空格
        summary = line[2 : m.start()].strip().rstrip(" ：:").strip()
        entries.append(
            {"summary": summary, "page": page, "slug": slug, "raw": line}
        )
    return entries


def extract_section(page_text: str, slug: str) -> str | None:
    """在详情页文本里找到 slug 匹配的 ## 标题,返回该章节(到下一个 ## 为止)。

    找不到返回 None(链接失效,调用方应兜底)。
    """
    if not slug:
        return None
    lines = page_text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith("## ") and not ln.startswith("### "):
            if slugify(ln[3:].strip()) == slug:
                start = i
                break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return "\n".join(lines[start:end]).strip()


def assemble(entries: list, wiki_dir) -> tuple:
    """给定选中的 index 条目,抽取对应详情章节,拼成 (context, sources)。

    context: 各详情章节原文(标注来自哪个详情页)。
    sources: 去重后的详情页文件名列表(永远不含 index.md)。
    """
    wiki_dir = Path(wiki_dir)
    parts = []
    sources = []
    cache = {}
    for e in entries:
        page = e["page"]
        if page not in cache:
            pf = wiki_dir / page
            cache[page] = pf.read_text(encoding="utf-8") if pf.exists() else ""
        text = cache[page]
        sec = extract_section(text, e["slug"]) if e["slug"] else None
        block = f"【{page}】"
        if sec:
            block += "\n" + sec
        else:
            # 链接失效兜底:用索引摘要行凑上下文,并提示
            block += "\n(⚠️ 双链失效,以下仅为索引摘要)" + e["summary"]
        parts.append(block)
        if page not in sources:
            sources.append(page)
    return "\n\n".join(parts), sources
