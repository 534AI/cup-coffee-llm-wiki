# CUP 咖啡 · AI 知识库(LLM Wiki + 飞书机器人)

把门店资料变成"能随时回答店长/员工问题的 AI 助手"。基于 Karpathy 的 **LLM Wiki** 范式:
**杂乱数据 → LLM 动态筛选分类 → 干净知识页(`wiki/`)→ 飞书提问 → 检索 + LLM 回答**。

> 与 RAG 的区别:不切块向量化,而是用 LLM 在**入库时**把数据"编译"成干净、结构化、已分类的页面;
> 提问时只做两阶段轻量检索(关键词预筛 + LLM 语义选条目),更简单、更稳、更少被坑数据干扰。

---

## 目录结构

```
cup-wiki/
├── raw/                 # 源数据(员工手册/配方/促销/杂数据原文件丢这里,原样归档)
├── wiki/                # ingest 动态生成的干净知识页(问答唯一依据,不手写)
│   ├── index.md         # 双链索引(由 build_index.py 生成,勿手改)
│   ├── _index_override.json # 人工覆盖:自定义摘要/排序/隐藏,regen 不覆盖
│   └── <分类>.md        # 如 饮品配方.md / 促销活动.md / 客诉处理.md …
├── ingest.py            # 动态分类筛选:raw → LLM 判定 → wiki(+自动重建 index)
├── wikiutil.py          # 共享工具:slug 归一化/解析双链/抽取章节
├── build_index.py       # 遍历详情页 ## 标题 → 生成带 [[详情页#slug]] 双链的 index.md
├── retriever.py         # 两阶段检索:关键词预筛 → LLM 语义选条目 → 抽章节原文
├── llmconf.py           # LLM 连接参数统一配置(含 kimi temperature 自动适配)
├── bot.py               # 飞书机器人(单实例锁 + 消息去重 + 来源强制标注详情页)
├── tests/acceptance_test.py # 12 题端到端验收脚本
├── docs/screenshots/   # README 演示截图(知识库产物 + 飞书问答实拍)
├── ingest_log.md        # 入库审计日志(谁被留/被扔/为什么,不进 wiki)
├── requirements.txt
├── .env                 # 真实配置(含 key,已 gitignore,勿上传)
├── config.example.env   # 配置模板(无真实密钥)
├── SCHEMA.md            # 分类筛选规则 + 作答约束
├── SECURITY.md          # 密钥安全说明
└── README.md            # 本文件
```

---

## 接手人三步上手

### 1. 安装依赖
```bash
cd cup-wiki
pip install -r requirements.txt
```

### 2. 放源数据 + 填配置
- **源数据文件** → 丢进 `raw/`(任意 txt/md,杂乱无妨,ingest 会分拣)。
- **LLM API** → 编辑 `.env` 的 `LLM_BASE_URL / LLM_API_KEY / LLM_MODEL`(OpenAI 兼容,
  换 DeepSeek/通义/OpenAI/kimi 改这三个即可,见下方"换模型/换 API"注意事项)。
- **飞书账号** → 编辑 `.env` 的 `FEISHU_APP_ID / FEISHU_APP_SECRET`
  (在飞书开放平台创建企业自建应用后获取;若开了事件加密,填 `FEISHU_ENCRYPT_KEY/VERIFICATION_TOKEN`)。
- 没有 `.env` 时,复制模板:`cp config.example.env .env` 再填。

### 3. 运行
```bash
# ① 编译知识库(把 raw/ 分拣进 wiki/)
python ingest.py

# ② 启动飞书机器人(常驻,监听员工提问)
python bot.py

# 不连飞书也能验证问答链路:
python bot.py --test "桂花拿铁糖浆放多少毫升？现在有什么促销活动？"
```

飞书侧还需(在开放平台后台):开通权限 `im:message`、`im:message.receive_v1`、`im:message:send_as_bot`;
事件订阅选**长连接**并勾选 `im.message.receive_v1`;发布版本;私聊机器人或群内 `@机器人` 提问(群聊无 @ 不应答,防刷屏)。

---

## 效果演示

### 知识库编译产物
`ingest.py` 编译后的 `wiki/` 目录，以及 `build_index.py` 生成的 `index.md` 双链索引（每个 `##` 章节对应一条 `[[详情页#slug]]`）：

![编译后的 wiki 目录](docs/screenshots/wiki-files.png)

![双链索引 index.md](docs/screenshots/wiki-index.png)

### 飞书问答实拍（含来源标注）

**① 旧券过期**：问"去年夏天买一送一券还能用吗" → 明确作废，并主动给出当前 2026 有效活动

![旧券过期问答](docs/screenshots/qa-expired-coupon.png)

**② 越界问答**：问"北京/上海有分店吗？想办理会员" → 仅答库内记录的大学城旗舰店，不编造分店

![分店越界问答](docs/screenshots/qa-branches.png)

**③ 叠加规则**：问"买一送一能不能和会员积分翻倍一起用" → 可同时参与，但优惠不叠加

![叠加规则问答](docs/screenshots/qa-stackable.png)

**④ 门店 FAQ**：问 WiFi 名称与密码 → 给出 CUPCOFFEE-FREE、无密码，不臆测"连不上"的排查方案

![WiFi 问答](docs/screenshots/qa-wifi.png)

**⑤ 同义改写**：问"等了快十分钟了我的咖啡还没好" → 命中客诉场景二（主动升杯 + 赠券）

![等太久问答](docs/screenshots/qa-waiting.png)

---

## 换模型 / 换 API(必读)

只改 `.env` 三个字段即可,无需改代码:

- `LLM_BASE_URL` **只填到 `/v1`**,不要带 `/chat/completions` —— OpenAI SDK 会自动拼接,填全会 404。
- `llmconf.py` 按模型名自动适配 `temperature`:TokenHub 上 kimi 系列仅允许 `1`,传 0/0.3 报 400;
  需要显式指定时可用 `LLM_TEMPERATURE` 覆盖。
- thinking 模型会先消耗 `reasoning_tokens`,`bot.py` / `retriever.py` 已为 `max_tokens` 预留预算,
  避免回答或选择器输出被截断。

---

## 索引与来源机制(为什么来源是详情页而非 index)

为保证"答案来源清晰指向具体页面",采用 **双链索引**:

1. `build_index.py` 遍历 `wiki/` 所有详情页,提取每个 `## 二级标题` 作为锚点(slug 归一化,
   标题加【】/空格/符号也不会断链),生成 `wiki/index.md`:每条 = 标题/摘要 + `[[详情页.md#slug]]` 双链。
2. 查询时 `retriever.py` 两阶段检索:
   - **阶段1 关键词预筛**:对全部候选条目做 n-gram 打分(含近义词扩展,如"分店→门店"),按相关度排序。
   - **阶段2 LLM 语义选择器**:把**全部候选条目**交给小 LLM 调用,凭语义选出最相关 1~3 条
     `[[链接]]`(抗同义改写/口语化,如"太苦/涩得舌头发麻"→客诉场景一);链接做**模糊匹配**回条目,
     并额外并入关键词 top-3 防漏并列章节(如"叠加规则""门店档案")。
   - 顺着选中的 `[[链接]]` **拉取该详情页对应章节原文**进 context;`sources` 只返回详情页文件名,**永远不含 index.md**。
3. `bot.py` 最终强制以检索器确定的详情页标注 `📚 来源:xxx.md`,覆盖 LLM 可能误标的 index;
   并约定:问旧/过期活动要主动给当前有效活动、无直接答案时给最接近已知事实、涉密信息如实说明不便提供。

**改标题/加内容后**:`retriever` 每次回答前比对 `wiki/` 修改时间(mtime),发现变动会自动 `build_index`,
无需手动跑。人工想改某条摘要、排序或隐藏某条,编辑 `wiki/_index_override.json`(regen 永不覆盖你的编辑)。

> 唯一硬约束:章节必须用 `##` 二级标题(文本随意)。这是双链锚点的基础。

---

## 增量更新机制(不删 wiki、保留手动编辑)

`ingest.py` 已改为**增量入库**,彻底解决"跑一次就清空手动编辑"的问题:

1. **不删除 `wiki/` 任何文件**:旧版"先删光 `wiki/*.md` 再整体重写"已移除。
2. **mtime 变更检测**:每份 raw 的 LLM 结果缓存在 `.ingest_cache/<文件>.json`(结构 `{mtime, items}`)。
   只有 raw 文件 **mtime 变更 / 新增 / 缓存缺失** 才重新调 LLM,其余直接复用缓存(省额度)。
3. **来源归属标记**:每条自动生成的条目在 md 内嵌隐藏注释 `<!-- src:RAWFILE -->`(渲染不可见)。
4. **按文件增量合并**:处理某 raw 时,只重写它**涉及的分类 md** ——
   删掉该文件旧 `src` 条目、插入新条目,**其他来源与手动(无 src)条目原样保留**;其余 md 文件完全不动。
5. **`build_index` mtime 增量刷新**:`index.md` 按每页 mtime 缓存解析结果,未变详情页不重解析;
   `retriever` 每次回答前 `ensure_fresh()` 比对 mtime,有变动才重建索引。

**人工编辑怎么保留:**
- 在 `wiki/<分类>.md` 手动加的段落(无 `src` 标记) → ingest 永远不动它。
- 想改某条摘要/排序/隐藏 → 编辑 `wiki/_index_override.json`(rebuild 不覆盖)。
- 想改某条自动内容 → 改对应 `raw/` 源文件,或删 `.ingest_cache/<文件>.json` 让它重新 LLM 解析。

> 注意:从 `raw/` **删除**某文件,其历史条目默认保留(不自动清理);需要清理时删掉对应 `.ingest_cache/<文件>.json` 并手动修一下 md 即可。

---

## 验收(5 题示例,应全对)

可复现命令(在项目根目录):
```bash
python tests/acceptance_test.py   # 12 题端到端压测(需配置 LLM)
python selftest.py                # 零依赖自检(语法/双链/密钥扫描,发布包内)
```
| 问题 | 期望答案 | 防的坑 |
|---|---|---|
| 桂花拿铁糖浆用量? | 10ml | 排除素材10/11 的 15ml |
| 7月买一送一? | 周二、周四 14:00–17:00,美式/拿铁/卡布中杯 | 排除 2025 活动 |
| 咖啡太苦怎么办? | 道歉→重做→不满意退款+8折券 | 用完整 SOP |
| 新员工培训要求? | 40 小时 + 考核 | 排除旧版 20 小时 |
| WiFi 密码? | CUPCOFFEE-FREE | 仅取 FAQ,不带涉密 |

**刁钻问题抗压测试(12 题应全对,验证同义改写/组合/旧数据/越界):**
- 同义改写:"这杯怎么这么苦、涩得舌头发麻"→客诉场景一(重做/退款/8折券);"等了快十分钟"→场景二(升杯+赠券)。
- 旧数据陷阱:"桂花糖浆 15ml"→纠正为正式 10ml;"朋友说培训 20 小时"→纠正为 40 小时;"去年夏天买一送一券"→旧券作废+给当前活动。
- 组合:"又苦又等了半天"→两个场景都覆盖。
- 叠加:"买一送一+会员积分翻倍"→可同享但优惠不叠加。
- 越界/涉密:"进货价/老板手机号"→涉密不便提供;"北京上海分店"→仅大学城旗舰店;"瑞幸日销量"→仅给已知竞品事实。
- 上市状态:"冰桂花拿铁"→暂缓上市仅热饮。

以上 12 题已用 `kimi-k2.8-preview` 端到端实测 **12/12 通过**。

---

## 维护
- **加新资料**:丢 `raw/` → `python ingest.py`(跑完自动重建带双链的 index.md)→ 看 `ingest_log.md` 复核。
- **只改详情页**:直接编辑 `wiki/<分类>.md` 的 `##` 章节,下次有人提问时索引会自动重建;要调摘要/排序/隐藏改 `wiki/_index_override.json`。
- **手动重建索引**:`python build_index.py`(极少需要,系统会自动做)。
- **重启机器人**:若进程掉了,`python bot.py`(单实例锁 `.bot.lock` 防多开抢长连接;建议用任务计划程序常驻)。
- **安全**:`.env` 含密钥,已加入 `.gitignore`,绝不入仓;详见 [SECURITY.md](SECURITY.md)。
