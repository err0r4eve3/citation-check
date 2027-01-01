---
name: citation-check
description: 核验参考文献是否真实存在、书目字段是否一致、是否被撤稿或更正（逐条对照 Crossref 与 OpenAlex），以及拟引用的断言是否被原文摘录支持、同一主题的断言之间是否矛盾。用于论文、比赛论文、报告、申请书交稿前，文献调研登记来源前，以及审查 AI 生成的参考文献列表。输入 .bib、.csv、.json 或 LaTeX 的 \bibitem。
metadata:
  author: local
  version: "1.2.0"
  updated_at: "2026-12-18"
---

# 引用核验

依据：
- CiteTracer（https://arxiv.org/abs/2605.08583）：分级取证加逐字段比对，对真实伪造引用检出 97.1%。
- HALLMARK（https://arxiv.org/abs/2607.18360）：规则比对在前、LLM 判断在后的级联误报最低，纯 LLM 查找误报高。

所以先跑脚本，再由人或 LLM 处理脚本标出的条目，不让 LLM 直接判断真伪。

## 运行

从本 skill 目录运行，或换成脚本绝对路径：

```bash
python3 scripts/check_citations.py /abs/refs.bib --json /abs/citation_check.json --cache /abs/citation_cache.json
```

- 输入：`.bib`；`.csv`（列名含 `doi`/`title`/`author(s)`/`year`/`journal`，或来源台账的 `url_or_path`、`authors_or_org`、`published_at`）；`.json` 对象列表；`.tex` 中的 `\bibitem`（按 GB/T 7714 拆作者和题名，不符合时整段检索）。
- `--cache` 保存接口响应，重跑和复核时不再联网。需要礼貌队列时设 `CITATION_CHECK_MAILTO=<邮箱>`。
- 只用 Python 标准库。每条 1–4 个请求，50 条约 2–4 分钟，长列表放后台运行。
- `--md <文件>` 另存 markdown 表。
- `--hop`（默认关）做二阶书目体检：对 `verified` 且有 DOI 的条目，从 OpenAlex 取它自己的参考文献，统计其中撤稿的数目；撤稿比例超过 `--hop-threshold`（默认 0.05）或撤稿数 ≥ 2 时标 `reference_unreliable`。这只是提示，因为一篇关键支撑文献若建立在不可靠文献上，风险会传到本文，但退出码不变。

## 判定

| 结果 | 含义 | 处理 |
| --- | --- | --- |
| `verified` | 库中找到，题名、年份、第一作者一致 | 仍要打开原文核对正文断言 |
| `mismatch` | 找到条目但字段不符，或 DOI 指向另一篇文献 | 打开 DOI 页面，改正书目；DOI 指向别的文献时按疑似编造处理 |
| `doi_unregistered` | doi.org 上该 DOI 不存在 | 疑似编造，删除或找到真实来源 |
| `not_found` | 无 DOI，检索不到足够相似的条目 | 中文期刊、书籍、标准、报告常见。人工到知网、出版社或标准库查原文 |
| `NOT_RUN` | 网络失败 | 重跑，不当作通过 |

条目同时有 DOI 和 arXiv 号时，脚本分别取两个 ID 对应的题名比对；题名不一致标 `cross_id_conflict`，退出码按 `mismatch` 处理。这类错误多半是 AI 把 A 论文的 DOI 和 B 论文的 arXiv 号拼进同一条目，所以按疑似编造处理。

撤稿、撤回、关注声明、更正单独列在标记列，来源是 Crossref `updated-by`（含 Retraction Watch 数据）和 OpenAlex `is_retracted`。书目一致的撤稿文献也会让退出码为 1。撤稿文献不能作为依据引用；如果是在讨论撤稿事件本身，就写明“已撤稿”。更正只需核对所引内容是否受影响。

## 断言核验

书目一致不等于文献支持你的断言。依据：DeepScholar-Bench（https://arxiv.org/abs/2508.20033）中所有系统的综合得分都不超过 31%，断言级核验是全行业短板（子代理读过，未复核）。做法仍是先规则、后判断。

断言台账 `claims.csv`，每条拟引用断言一行：

| 列 | 内容 |
| --- | --- |
| `claim_id`、`subproblem` | 编号，所属子问题 |
| `claim` | 你要写进结论或论文的那句话 |
| `source_key`、`locator` | 来源编号（如 L03），页码、节号、表号或公式号 |
| `quote` | 原文逐字摘录，只摘支持这条断言的一两句 |
| `topic`、`value`、`unit` | 可选。同一个量用同一个 topic；value 写数或 `a-b` 区间 |
| `role` | 可选。`core`（核心实证支撑，缺省）或 `background`（背景提及）。背景引文判 partial/not_entailed 只记 WARN，核心引文保持 FAIL |
| `polarity` | 可选。`supporting`、`contrasting`、`mentioning`。≥10 条而没有一条 contrasting 时提示“缺少批驳性引文” |

```bash
pdftotext /abs/papers/L03_Smith_2020.pdf /abs/papers/L03_Smith_2020.txt     # 每篇 A 级都转一份文本
python3 scripts/check_claims.py /abs/claims.csv --texts /abs/papers --pack /abs/claims_review/<日期>
# 把 prompt.md 交给一个或多个独立的新评审，结果写进 verdicts/
python3 scripts/check_claims.py /abs/claims.csv --texts /abs/papers --verdicts /abs/claims_review/<日期>/verdicts --json /abs/claims_check.json
```

- 规则层：缺字段、摘录在原文文本里找不到（逐字比较，已忽略换行、断词连字符和空白）、断言里有摘录中没有的数字、同一 topic 下不同来源的数值区间不重叠（CONFLICT）。双栏 PDF 用 `pdftotext` 默认模式，不加 `-layout`，否则两栏交错在一行。公式符号常被转丢（如 ε），摘录避开符号，只摘文字和数字。
- 判断层：评审只看断言和摘录，看不到本队的推理、规则层结论和其他评审的结果。每条判 entailed / partial / not_entailed / contradicted，同一 topic 的跨来源断言另判是否矛盾。全部评审都判 entailed 才算通过；评审之间不一致记 disputed，交人工。命令行评审的调用方法见 `rubric-review` 第 3 节。
- 处理：partial 和 disputed 多半是断言扩大了范围或去掉了条件，改写断言；contradicted 删除断言或换来源；摘录在原文里找不到，就回到原文重新摘。不为了通过而改摘录。CONFLICT 先看适用条件：条件不同就拆成两个 topic 并写明条件，条件相同才是真矛盾，写出取舍理由或交给实验判定。

退出码：全部 PASS 且无矛盾为 0；有 FAIL、未判（PENDING）或矛盾为 1；台账格式错误为 2。

实测（2026-11-04，测试夹具 `tests/claims/`，原文为 arXiv 1412.6980 与 2610.41391 的段落）：11 条断言中，数字改大、摘录被改写、缺定位 3 条由规则拦下；“多次取均值也不能改善”这类无数字的夸大，规则放行，Claude Sonnet 与 Codex gpt-5.6-luna 都判 contradicted；去掉“总体规模”范围限定的一条，两个评审意见不一，记 disputed；其余 6 条正确通过。

## 边界

- `check_citations.py` 只证明文献存在、书目一致；断言是否被支持用 `check_claims.py`。`check_claims.py` 只判断摘录是否支持断言，不判断摘录是否代表全文结论：摘录是否断章取义，导读时要看上下文。
- 库的覆盖不完整：中文文献、会议论文集和灰色文献常查不到，所以 `not_found` 不等于伪造。
- 参考文献里的 AI 工具条目（MathorCup 要求列出）没有 DOI，`not_found` 属预期；人工核对工具名称、版本、开发机构和使用日期。
- 年份差 1 只作提示（在线版和印刷版的年份常不同）；期刊名不同只作提示（缩写常见）。
- 不要为了让脚本通过而改书目。改书目必须以原文页面为准。

## 结果去向

- 写进来源台账的核验状态列。领域 skill 有台账时用它的，例如 `math-modeling-competition` 的 `source_ledger.csv`。
- 交稿前预检附上 `citation_check.json` 和 `claims_check.json`。非 `verified` 条目、带撤稿标记的条目、非 PASS 的断言和矛盾，逐条写处理结论。
