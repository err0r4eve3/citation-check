# citation-check

核验参考文献的 Claude Code 技能：文献是否真实存在，书目字段是否一致，是否被撤稿或更正，以及论文里的断言是否被原文支持。

## 内容

- `SKILL.md`：流程和判定标准
- `scripts/`：对照 Crossref 与 OpenAlex 的书目核验，以及断言核对
- `tests/`：离线测试，用缓存的接口响应

## 安装

```bash
git clone https://github.com/err0r4eve3/citation-check ~/.claude/skills/citation-check
```

Claude Code 会按 `SKILL.md` 的描述自动调用，也可以输入 `/citation-check`。Codex 用户把目录放到 `~/.agents/skills/citation-check`。脚本只用 Python 3 标准库。核验时要联网访问 Crossref 和 OpenAlex。

## 用法

```bash
cd ~/.claude/skills/citation-check
python3 -m unittest discover -s tests
python3 scripts/check_claims.py --help
```

## 配套技能

文献检索用 [literature-research](https://github.com/err0r4eve3/literature-research)，按评审标准打分用 [rubric-review](https://github.com/err0r4eve3/rubric-review)。

## 许可

[MIT](LICENSE)
