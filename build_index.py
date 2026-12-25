"""
半自动重建 wiki/index.md(双链索引)
====================================
遍历 wiki/ 下所有【详情页】(排除 index.md 自身与覆盖文件),
提取每页的 `## 二级标题` 作为锚点,生成 `[[详情页.md#slug]]` 双链条目。

设计要点(对应已确认方案):
1. 锚点用「归一化 slug」而非裸标题 —— 标题里加 【】、空格、特殊符都不会断链。
2. 人工覆盖:wiki/_index_override.json 里按 slug 维护 summary/order/hidden,
   rebuild 永远不会覆盖你的编辑;标题改名时按相似度自动继承旧覆盖。
3. 链接校验:若某双链在当前详情页找不到对应标题,打印 ⚠️ 告警。
4. mtime 自检:ensure_fresh() 比对详情页修改时间,有变动才重建,无常驻进程。

运行:  python build_index.py          # 立即重建
      (ingest.py 入库后也会自动调用)
"""

import json
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from wikiutil import slugify, parse_index, extract_section

ROOT = Path(__file__).resolve().parent
WIKI = ROOT / "wiki"
OVERRIDE = WIKI / "_index_override.json"
STATE = WIKI / ".index_state.json"
PARSE_CACHE = WIKI / ".index_parse_cache.json"  # 每页按 mtime 缓存 headings,未变页不重解析

# 不参与索引/状态签名的文件
_SKIP = {"index.md", "_index_override.json", ".index_state.json", ".index_parse_cache.json"}


def _read_override() -> dict:
    if OVERRIDE.exists():
        try:
            return json.loads(OVERRIDE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _detail_pages() -> dict:
    """返回 {文件名: 文本} 仅含详情页(排除 index/覆盖/状态)。"""
    pages = {}
    if not WIKI.exists():
        return pages
    for f in WIKI.iterdir():
        if f.suffix == ".md" and f.name not in _SKIP:
            pages[f.name] = f.read_text(encoding="utf-8")
    return pages


def _extract_headings(page_text: str) -> list:
    out = []
    for ln in page_text.splitlines():
        if ln.startswith("## ") and not ln.startswith("### "):
            h = ln[3:].strip()
            if h:
                out.append(h)
    return out


def _build_entries(page: str, headings: list, override: dict, old_slugs: list):
    """为一页生成条目列表,带排序;标题改名时按相似度继承旧覆盖。"""
    items = []
    for h in headings:
        slug = slugify(h)
        ov = override.get(slug)
        # 标题改名继承:当前 slug 没有覆盖,但有高度相似的旧 slug 曾有覆盖
        if ov is None and old_slugs:
            best, best_r = None, 0.0
            for os_ in old_slugs:
                r = SequenceMatcher(None, os_, slug).ratio()
                if r > best_r:
                    best_r, best = r, os_
            if best_r >= 0.85 and override.get(best):
                ov = override.get(best)
        if ov and ov.get("hidden"):
            continue
        summary = (ov or {}).get("summary") or h
        order = (ov or {}).get("order", 0)
        items.append((order, f"- {summary} [[{page}#{slug}]]"))
    items.sort(key=lambda x: x[0])
    return [it for _, it in items]


def build() -> None:
    pages = _detail_pages()
    override = _read_override()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 读取上次 build 记录的标题 slug,用于"改名继承覆盖"
    old_slugs = []
    if STATE.exists():
        try:
            st = json.loads(STATE.read_text(encoding="utf-8"))
            old_slugs = st.get("_headings", [])
        except Exception:
            pass

    # 每页解析缓存:未变页(按 mtime 比对)复用 headings,不重解析 —— mtime 增量刷新
    pcache = {}
    if PARSE_CACHE.exists():
        try:
            pcache = json.loads(PARSE_CACHE.read_text(encoding="utf-8"))
        except Exception:
            pcache = {}
    new_pcache = {}

    lines = [
        "# CUP 咖啡知识库索引",
        "",
        f"> 由 build_index.py 自动编译于 {now}。每条索引条目双链到详情页具体章节;",
        "> 被剔除的旧版/涉密/错误资料见根目录 ingest_log.md。",
        "",
        "本索引为检索入口,条目与详情章节一一双链;人工可在 _index_override.json",
        "维护每条的摘要/排序/隐藏,rebuild 不会覆盖你的编辑。",
        "",
        "## 分类与条目",
        "",
    ]

    total = 0
    for page in sorted(pages.keys()):
        try:
            m = (WIKI / page).stat().st_mtime
        except Exception:
            m = 0
        if page in pcache and pcache[page].get("mtime") == m:
            headings = pcache[page]["headings"]  # 未变页:复用缓存,不重解析
        else:
            headings = _extract_headings(pages[page])  # 变更页:重新解析
        new_pcache[page] = {"mtime": m, "headings": headings}
        if not headings:
            continue
        cat = page[:-3]  # 去 .md
        items = _build_entries(page, headings, override, old_slugs)
        if not items:
            continue
        lines.append(f"### {cat}（{len(items)} 条）")
        lines.extend(items)
        lines.append("")
        total += len(items)

    (WIKI / "index.md").write_text("\n".join(lines), encoding="utf-8")

    # 链接校验 + 状态写入(含本页所有 slug,供下次改名继承)
    _validate_and_state(pages)
    # 保存每页解析缓存(供下次 mtime 增量刷新复用)
    try:
        PARSE_CACHE.write_text(json.dumps(new_pcache, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    print(f"✅ index.md 重建完成:共 {total} 条双链。", flush=True)


def _validate_and_state(pages: dict) -> None:
    entries = parse_index(WIKI / "index.md")
    broken = 0
    for e in entries:
        text = pages.get(e["page"], "")
        if e["slug"] and extract_section(text, e["slug"]) is None:
            broken += 1
            print(
                f"  ⚠️ 双链失效(下次 rebuild 或改标题后会自动重映射): "
                f"[[{e['page']}#{e['slug']}]]",
                flush=True,
            )
    # 状态:详情页 mtime 签名(排除 index/覆盖/状态自身) + 各页 slug 列表
    sig = {}
    all_slugs = []
    for name, text in pages.items():
        try:
            sig[name] = (WIKI / name).stat().st_mtime
        except Exception:
            sig[name] = 0
        all_slugs.extend(slugify(h) for h in _extract_headings(text))
    state = dict(sig)
    state["_headings"] = all_slugs
    STATE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if broken:
        print(f"  ℹ️ 共 {broken} 条双链失效,已打印告警。", flush=True)


def ensure_fresh(wiki_dir: str | None = None) -> None:
    """比对详情页 mtime 与上次 build 状态,有变动则重建。

    用于 retriever 在每次回答前调用,实现"按需 + mtime 自检"(无常驻进程)。
    """
    wd = Path(wiki_dir) if wiki_dir else WIKI
    pages = [f.name for f in wd.glob("*.md") if f.name not in _SKIP]
    state = {}
    sp = wd / ".index_state.json"
    if sp.exists():
        try:
            state = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    changed = not (wd / "index.md").exists()
    for name in pages:
        try:
            m = (wd / name).stat().st_mtime
        except Exception:
            m = 0
        if state.get(name) != m:
            changed = True
            break
    if changed:
        build()  # build 固定使用模块级 WIKI(即 cup-wiki/wiki)


if __name__ == "__main__":
    build()
