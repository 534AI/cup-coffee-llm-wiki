# 密钥安全说明

本项目**不含任何真实 API Key 或飞书凭证**。

| 风险项 | 处理方式 |
|---|---|
| `.env`（真实密钥） | 已加入 `.gitignore`，绝不入仓、不进发布包 |
| `config.example.env` | 仅含占位符，供他人复制改填 |
| 代码内硬编码 | 无；所有凭证统一从 `.env` 读取，经 `llmconf.py` 分发 |
| 缓存/锁文件 | `.ingest_cache/`、`.bot.lock`、`wiki/.index_parse_cache.json` 已忽略 |
| 本机绝对路径 | 发布包已去除 `WIKI_DIR` 绝对路径与用户名 |

## 首次运行
```bash
cp config.example.env .env
# 编辑 .env 填入自己的 LLM_API_KEY（OpenAI 兼容接口）
# LLM_BASE_URL 只填到 /v1，不要带 /chat/completions
pip install -r requirements.txt
python bot.py --test "桂花拿铁糖浆放多少毫升？"
python tests/acceptance_test.py
```

## 发布前自检
```bash
python selftest.py    # 零依赖自检：语法 + 双链 + 密钥扫描
```
打包脚本 `build_cup_wiki_release.py` 内置打前密钥扫描（命中即中止）与打后 zip 二次复核
（`.env` 数量必须为 0、无 `sk-` / 32位hex.后缀 / `cli_` 等密钥形态）。

## 若你曾经误提交过密钥
1. 立即到服务商后台**轮换（作废旧 Key、生成新 Key）**——删除提交记录不等于密钥未泄露。
2. 用 `git filter-repo` 或 BFG 清理历史，再强制推送。
3. 在 GitHub 仓库设置中开启 **Secret scanning / Push protection**。
