"""书目核验：逐条对照 Crossref / OpenAlex 的元数据，查撤稿与更正。只用标准库。

用法:
  python3 check_citations.py refs.bib [--json out.json] [--cache cache.json] [--no-openalex]
                             [--md out.md] [--hop] [--hop-threshold 0.05]
输入: .bib、.csv（列名含 doi/title/author(s)/year/journal，或 source_ledger 的 url_or_path 等）、
      .json（对象列表，同名字段）、.tex（\\bibitem 自由文本）。
判定: verified / mismatch / not_found / doi_unregistered / NOT_RUN；另报撤稿、关注声明、更正。
跨 ID 拼接（默认开启）：条目同时有 DOI 和 arXiv ID，两者题名相似度低于题名比对阈值 → 标记 cross_id_conflict，退出码 1。
--hop（默认关闭，耗时）：对 verified 且有 DOI 的条目，统计其参考文献中被撤稿的比例；超过 --hop-threshold 或撤稿数 >= 2
  标记 reference_unreliable（只提示，不影响退出码）。
退出码: 全部 verified、无撤稿且无 cross_id_conflict 为 0，否则为 1。只证明文献存在且书目一致，不证明它支持正文断言。
环境变量 CITATION_CHECK_MAILTO：填邮箱可进入 Crossref/OpenAlex 的礼貌队列。
"""
import argparse
import csv
import difflib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>{},]+", re.I)
TITLE_OK, TITLE_PARTIAL = 0.92, 0.75
FLAG_TYPES = {"retraction": "撤稿", "withdrawal": "撤回", "removal": "移除",
              "expression_of_concern": "关注声明", "correction": "更正", "erratum": "勘误"}
SEVERE = {"retraction", "withdrawal", "removal"}
ARXIV_NEW = r"\d{4}\.\d{4,5}"
ARXIV_OLD = r"[a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7}"
ARXIV_ID = rf"(?:{ARXIV_NEW}|{ARXIV_OLD})(?:v\d+)?"
ARXIV_DOI_RE = re.compile(rf"^10\.48550/arxiv\.({ARXIV_ID})$", re.I)
ARXIV_TEXT_RE = [re.compile(rf"arxiv\.org/(?:abs|pdf)/({ARXIV_ID})", re.I),
                 re.compile(rf"arxiv\s*[:=]?\s*({ARXIV_ID})", re.I)]
HOP_THRESHOLD, HOP_MIN_RETRACTED = 0.05, 2


class NetError(Exception):
    pass


# ---------- 网络（测试中替换 http_get_json） ----------
def http_get_json(url):
    """返回 (status, json或None)。网络失败抛 NetError。"""
    mail = os.environ.get("CITATION_CHECK_MAILTO", "")
    ua = "citation-check/1.0" + (f" (mailto:{mail})" if mail else "")
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return e.code, None
        raise NetError(f"HTTP {e.code} {url}")
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        raise NetError(f"{type(e).__name__}: {e}")


class Client:
    def __init__(self, cache_path=None, delay=0.1):
        self.cache_path = Path(cache_path) if cache_path else None
        self.cache = json.loads(self.cache_path.read_text()) if self.cache_path and self.cache_path.exists() else {}
        self.delay = delay

    def get(self, url):
        if url in self.cache:
            st, js = self.cache[url]
            return st, js
        st, js = http_get_json(url)
        self.cache[url] = [st, js]
        if self.delay:
            time.sleep(self.delay)
        return st, js

    def save(self):
        if self.cache_path:
            self.cache_path.write_text(json.dumps(self.cache, ensure_ascii=False))


def mail_q():
    m = os.environ.get("CITATION_CHECK_MAILTO", "")
    return f"&mailto={urllib.parse.quote(m)}" if m else ""


# ---------- 解析输入 ----------
def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"\\[a-z]+|[{}$]", "", s)
    return re.sub(r"[\W_]+", "", s)


def sim(a, b):
    a, b = norm(a), norm(b)
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def contained(title, text):
    """候选题名在自由文本中出现的程度（用于 \\bibitem）。"""
    t, x = norm(title), norm(text)
    if not t or not x:
        return 0.0
    m = difflib.SequenceMatcher(None, t, x, autojunk=False)
    return sum(b.size for b in m.get_matching_blocks()) / len(t)


def author_names(authors):
    """按 and / ; / ， / 、 切分，保留完整姓名；姓名顺序不确定，比较时按词元匹配。"""
    return [a.strip() for a in re.split(r"\s+and\s+|;|，|、", authors or "") if a.strip()]


def author_match(name, cand_authors):
    toks = [norm(t) for t in re.split(r"[\s,.]+", name) if len(norm(t)) >= 2] or [norm(name)]
    for c in cand_authors:
        c = norm(c)
        if c and any(t == c or (len(t) >= 2 and (t in c or c in t)) for t in toks):
            return True
    return False


GBT = re.compile(r"^(?P<au>[^.\[]+?)\.\s*(?P<ti>[^\[]+?)\s*\[(?:[A-Z]{1,2})(?:/OL)?\]\.?\s*(?P<rest>.*)$")


def parse_bibitem(key, raw):
    """GB/T 7714 格式拆出作者与题名；不符合时整段作检索文本。"""
    m = GBT.match(raw)
    if not m:
        return make_rec(key, {"raw": raw, "note": raw, "year": raw})
    au = [a.strip() for a in re.split(r",|，", m.group("au")) if a.strip() and a.strip() not in ("等", "et al")]
    return make_rec(key, {"title": m.group("ti").strip(), "author": " and ".join(au), "note": raw,
                          "year": raw, "journal": m.group("rest").split(",")[0], "raw": raw})


def parse_bib(text):
    entries = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", text):
        if m.group(1).lower() in ("comment", "string", "preamble"):
            continue
        i, depth, start = m.end(), 1, m.end()
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        body = text[start:i - 1]
        fields = {}
        for f in re.finditer(r"(\w+)\s*=\s*", body):
            j = f.end()
            if j < len(body) and body[j] == "{":
                d, k = 1, j + 1
                while k < len(body) and d:
                    d += {"{": 1, "}": -1}.get(body[k], 0)
                    k += 1
                val = body[j + 1:k - 1]
            elif j < len(body) and body[j] == '"':
                k = body.find('"', j + 1)
                val = body[j + 1:k]
            else:
                val = re.match(r"[^,\n]*", body[j:]).group(0)
            fields.setdefault(f.group(1).lower(), re.sub(r"\s+", " ", val).strip())
        entries.append(make_rec(m.group(2), fields))
    return entries


def clean_arxiv(x):
    return re.sub(r"v\d+$", "", (x or "").strip(), flags=re.I).lower()


def arxiv_from_doi(doi):
    m = ARXIV_DOI_RE.match((doi or "").strip())
    return clean_arxiv(m.group(1)) if m else ""


def explicit_arxiv(f):
    """bib 的 eprint/arxiv/archivePrefix 字段，或 url/note 等文本里的 arXiv 号（不含 DOI 推出的那一个）。"""
    prefix = (f.get("archiveprefix") or f.get("eprinttype") or "").strip().lower()
    for key in ("arxiv", "arxivid", "arxiv_id", "eprint"):
        v = (f.get(key) or "").strip()
        if not v or (key == "eprint" and prefix and prefix != "arxiv"):
            continue
        m = re.search(rf"^(?:arxiv\s*:\s*)?({ARXIV_ID})$", v, re.I)
        if m:
            return clean_arxiv(m.group(1))
    for key in ("url", "url_or_path", "note", "raw"):
        for rx in ARXIV_TEXT_RE:
            m = rx.search(f.get(key) or "")
            if m:
                return clean_arxiv(m.group(1))
    return ""


def make_rec(key, f):
    doi = f.get("doi", "")
    if not doi:
        for v in (f.get("url", ""), f.get("url_or_path", ""), f.get("note", "")):
            m = DOI_RE.search(v or "")
            if m:
                doi = m.group(0)
                break
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi.strip(), flags=re.I).rstrip(".")
    doi_arxiv = arxiv_from_doi(doi)
    year = re.search(r"(19|20)\d{2}", f.get("year", "") or f.get("published_at", "") or f.get("date", ""))
    return {
        "key": key,
        "title": f.get("title", ""),
        "authors": author_names(f.get("author") or f.get("authors") or f.get("authors_or_org", "")),
        "year": int(year.group(0)) if year else None,
        "container": f.get("journal") or f.get("booktitle") or f.get("container", ""),
        "doi": doi,
        "arxiv": explicit_arxiv(f),
        "doi_arxiv": doi_arxiv,
        "raw": f.get("raw", ""),
    }


def parse_input(path):
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    suf = p.suffix.lower()
    if suf == ".bib":
        return parse_bib(text)
    if suf == ".json":
        return [make_rec(str(r.get("key") or r.get("id") or i + 1), {k.lower(): str(v) for k, v in r.items()})
                for i, r in enumerate(json.loads(text))]
    if suf == ".csv":
        rows = list(csv.DictReader(text.splitlines()))
        return [make_rec(r.get("id") or r.get("key") or str(i + 1), {k.lower(): v or "" for k, v in r.items() if k})
                for i, r in enumerate(rows)]
    if suf == ".tex":
        recs = []
        for m in re.finditer(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}(.*?)(?=\\bibitem|\\end\{thebibliography\})", text, re.S):
            recs.append(parse_bibitem(m.group(1), re.sub(r"\s+", " ", m.group(2)).strip()))
        return recs
    raise SystemExit(f"不支持的输入类型：{suf}")


# ---------- 元数据 ----------
def from_crossref(it):
    return {
        "source": "crossref",
        "doi": it.get("DOI", ""),
        "title": (it.get("title") or [""])[0],
        "authors": [a.get("family") or a.get("name", "") for a in it.get("author", [])],
        "year": next((d[0][0] for k in ("published-print", "published-online", "issued", "created")
                      for d in [(it.get(k) or {}).get("date-parts") or [[None]]] if d and d[0] and d[0][0]), None),
        "container": (it.get("container-title") or [""])[0],
        "flags": sorted({u.get("type", "").lower().replace("-", "_") for u in it.get("updated-by", [])} & set(FLAG_TYPES)),
    }


def from_openalex(w):
    return {
        "source": "openalex",
        "doi": (w.get("doi") or "").replace("https://doi.org/", ""),
        "title": w.get("title") or w.get("display_name") or "",
        "authors": [n.split()[-1] for a in w.get("authorships", [])
                    for n in [(a.get("author") or {}).get("display_name") or ""] if n.strip()],
        "year": w.get("publication_year"),
        "container": ((w.get("primary_location") or {}).get("source") or {}).get("display_name", "") or "",
        "flags": ["retraction"] if w.get("is_retracted") else [],
    }


def title_score(rec, cand):
    return sim(rec["title"], cand["title"]) if rec["title"] else contained(cand["title"], rec["raw"])


def compare(rec, cand):
    problems, notes = [], []
    ts = title_score(rec, cand)
    if ts < TITLE_PARTIAL:
        problems.append(f"题名不符({ts:.2f})：库中为《{cand['title'][:60]}》")
    elif ts < TITLE_OK:
        notes.append(f"题名近似({ts:.2f})")
    if rec["year"] and cand["year"]:
        d = abs(rec["year"] - cand["year"])
        if d > 1:
            problems.append(f"年份不符：{rec['year']} vs {cand['year']}")
        elif d == 1:
            notes.append(f"年份差 1（在线/印刷版）：{cand['year']}")
    author_ok = None
    if rec["authors"] and cand["authors"]:
        author_ok = author_match(rec["authors"][0], cand["authors"])
        if not author_ok:
            problems.append(f"第一作者不符：{rec['authors'][0]} vs {', '.join(cand['authors'][:3])}")
    elif not rec["title"] and rec["raw"] and cand["authors"]:
        author_ok = any(norm(c) and norm(c) in norm(rec["raw"]) for c in cand["authors"][:3])
        if not author_ok:
            problems.append("自由文本中未见库中作者名")
    if TITLE_PARTIAL <= ts < TITLE_OK and not author_ok:
        problems.append("题名仅近似且作者未确认，可能错配")
    if rec["container"] and cand["container"] and sim(rec["container"], cand["container"]) < 0.5:
        notes.append(f"期刊/会议名不同（缩写常见）：{cand['container'][:50]}")
    return ts, problems, notes


def search(client, rec, use_openalex):
    q = rec["title"] or rec["raw"]
    if rec["title"] and rec["authors"]:
        q += " " + rec["authors"][0]
    if rec["year"] and rec["title"]:
        q += f" {rec['year']}"
    q = q[:300]
    cands = []
    st, js = client.get("https://api.crossref.org/works?rows=5&query.bibliographic=" + urllib.parse.quote(q) + mail_q())
    if st == 200 and js:
        cands += [from_crossref(it) for it in js["message"].get("items", [])]
    best = max(cands, key=lambda c: title_score(rec, c), default=None)
    if use_openalex and (best is None or title_score(rec, best) < TITLE_OK):
        st, js = client.get("https://api.openalex.org/works?per-page=5&search=" + urllib.parse.quote(q) + mail_q())
        if st == 200 and js:
            cands += [from_openalex(w) for w in js.get("results", [])]
            best = max(cands, key=lambda c: title_score(rec, c), default=None)
    return best


def cross_id_check(client, rec, doi_cand):
    """DOI 与 arXiv 号分别取题名；相似度低于题名比对阈值即拼接冲突。无 arXiv 号或与 DOI 同一篇时返回 None。"""
    arx = rec.get("arxiv", "")
    if not (rec["doi"] and arx and doi_cand) or arx == rec.get("doi_arxiv"):
        return None
    out = {"arxiv_id": arx, "doi_title": doi_cand["title"], "arxiv_title": None, "similarity": None, "conflict": False}
    try:
        st, js = client.get("https://api.openalex.org/works/doi:" + urllib.parse.quote("10.48550/arXiv." + arx, safe="/"))
    except NetError as e:
        out["note"] = f"arXiv 题名取不到（{e}），跨 ID 未核对"
        return out
    if st != 200 or not js:
        out["note"] = f"OpenAlex 无 arXiv:{arx} 的记录，跨 ID 未核对"
        return out
    out["arxiv_title"] = js.get("title") or js.get("display_name") or ""
    out["similarity"] = round(sim(doi_cand["title"], out["arxiv_title"]), 3)
    out["conflict"] = out["similarity"] < TITLE_PARTIAL
    return out


def hop_check(client, doi, threshold):
    """二阶体检：取 DOI 的 referenced_works，批量查 is_retracted，统计撤稿数和比例。"""
    st, js = client.get("https://api.openalex.org/works/doi:" + urllib.parse.quote(doi, safe="/")
                        + "?select=id,referenced_works" + mail_q())
    if st != 200 or not js:
        return {"error": "OpenAlex 无该 DOI 的记录"}
    refs = [r.rsplit("/", 1)[-1] for r in js.get("referenced_works") or []]
    retracted, checked = [], 0
    for i in range(0, len(refs), 50):
        chunk = refs[i:i + 50]
        st, js2 = client.get("https://api.openalex.org/works?filter=openalex:" + "|".join(chunk)
                             + "&select=id,is_retracted&per-page=50" + mail_q())
        if st == 200 and js2:
            for w in js2.get("results", []):
                checked += 1
                if w.get("is_retracted"):
                    retracted.append(w["id"].rsplit("/", 1)[-1])
    ratio = len(retracted) / checked if checked else 0.0
    return {"references": len(refs), "checked": checked, "retracted": len(retracted),
            "retracted_ids": sorted(retracted), "ratio": round(ratio, 4), "threshold": threshold,
            "unreliable": ratio > threshold or len(retracted) >= HOP_MIN_RETRACTED}


def check_one(client, rec, use_openalex=True, hop=False, hop_threshold=HOP_THRESHOLD):
    res = {"key": rec["key"], "input_doi": rec["doi"], "verdict": None, "matched": None,
           "problems": [], "notes": [], "flags": [], "marks": [], "cross_id": None, "hop": None}
    try:
        cand = None
        doi_cand = None
        if rec["doi"]:
            st, js = client.get("https://api.crossref.org/works/" + urllib.parse.quote(rec["doi"], safe="/") + mail_q().replace("&", "?", 1))
            if st == 200 and js:
                cand = from_crossref(js["message"])
            elif use_openalex:
                st, js = client.get("https://api.openalex.org/works/doi:" + urllib.parse.quote(rec["doi"], safe="/"))
                if st == 200 and js:
                    cand = from_openalex(js)
            if cand is None:
                st, js = client.get("https://doi.org/api/handles/" + urllib.parse.quote(rec["doi"], safe="/"))
                if st in (404, 410) or (js and js.get("responseCode") == 100):
                    res.update(verdict="doi_unregistered", problems=[f"DOI 未注册：{rec['doi']}（疑似编造）"])
                    return res
                res["notes"].append("DOI 已注册但 Crossref/OpenAlex 无元数据，改用题录检索")
        doi_cand = cand
        if cand is None:
            cand = search(client, rec, use_openalex)
            if cand is None or title_score(rec, cand) < TITLE_PARTIAL:
                res.update(verdict="not_found", notes=res["notes"] + ["库中未找到匹配条目（中文文献、书籍、报告、标准常见），需人工核对原文"])
                return res
            if not rec["doi"] and cand["doi"]:
                res["notes"].append(f"可补 DOI：{cand['doi']}")
        ts, problems, notes = compare(rec, cand)
        if rec["doi"] and ts < TITLE_PARTIAL:
            problems[0] = "DOI 指向另一篇文献，" + problems[0]
        flags = set(cand["flags"])
        if norm(cand["title"]).startswith("retracted"):
            flags.add("retraction")
        if use_openalex and cand["source"] == "crossref" and cand["doi"]:
            st, js = client.get("https://api.openalex.org/works/doi:" + urllib.parse.quote(cand["doi"], safe="/"))
            if st == 200 and js and js.get("is_retracted"):
                flags.add("retraction")
        res.update(verdict="mismatch" if problems else "verified", problems=problems,
                   notes=res["notes"] + notes, flags=sorted(flags),
                   matched={k: cand[k] for k in ("source", "doi", "title", "year", "container")})
        cx = cross_id_check(client, rec, doi_cand)
        if cx:
            res["cross_id"] = cx
            if cx.get("note"):
                res["notes"].append(cx["note"])
            if cx["conflict"]:
                res["marks"].append("cross_id_conflict")
                res["problems"].append(f"DOI 与 arXiv:{cx['arxiv_id']} 题名不符({cx['similarity']:.2f})："
                                       f"《{cx['doi_title'][:50]}》 vs 《{cx['arxiv_title'][:50]}》")
        if hop and res["verdict"] == "verified" and (cand["doi"] or rec["doi"]):
            try:
                res["hop"] = hop_check(client, cand["doi"] or rec["doi"], hop_threshold)
            except NetError as e:
                res["hop"] = {"error": f"网络失败：{e}"}
            if res["hop"].get("unreliable"):
                res["marks"].append("reference_unreliable")
            if res["hop"].get("error"):
                res["notes"].append("二阶体检未完成：" + res["hop"]["error"])
    except NetError as e:
        res.update(verdict="NOT_RUN", problems=[f"网络失败：{e}"])
    return res


def cross_cell(r):
    cx = r.get("cross_id")
    if not cx:
        return "-"
    if cx.get("similarity") is None:
        return "未核对"
    return ("cross_id_conflict" if cx["conflict"] else "一致") + f"({cx['similarity']:.2f})"


def hop_cell(r):
    h = r.get("hop")
    if not h:
        return "-"
    if h.get("error"):
        return "未完成"
    return ("reference_unreliable " if h["unreliable"] else "") + f"{h['retracted']}/{h['checked']}"


def to_markdown(results, hop):
    cols = ["key", "verdict", "撤稿/更正", "cross_id_conflict", "reference_unreliable", "说明"]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in results:
        cell = lambda t: str(t).replace("|", "\\|").replace("\n", " ")
        lines.append("| " + " | ".join(cell(x) for x in (
            r["key"], r["verdict"], "、".join(FLAG_TYPES[f] for f in r["flags"]) or "-", cross_cell(r),
            hop_cell(r) if hop else "未运行 --hop", "；".join(r["problems"] + r["notes"]))) + " |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--json", help="完整结果写入此 JSON")
    ap.add_argument("--cache", help="请求缓存文件，重跑时复用")
    ap.add_argument("--no-openalex", action="store_true")
    ap.add_argument("--md", help="Markdown 报告写入此文件")
    ap.add_argument("--hop", action="store_true", help="二阶体检：统计 verified 条目参考文献中的撤稿比例（耗时，需要 OpenAlex）")
    ap.add_argument("--hop-threshold", type=float, default=HOP_THRESHOLD,
                    help="撤稿比例超过此值标 reference_unreliable（默认 0.05；撤稿数 >= 2 也标）")
    a = ap.parse_args(argv)
    if a.hop and a.no_openalex:
        ap.error("--hop 需要 OpenAlex，不能与 --no-openalex 同用")
    recs = parse_input(a.input)
    client = Client(a.cache)
    results = []
    try:
        for rec in recs:
            results.append(check_one(client, rec, not a.no_openalex, a.hop, a.hop_threshold))
    finally:
        client.save()
    bad = 0
    for r in results:
        severe = [f for f in r["flags"] if f in SEVERE]
        bad += r["verdict"] != "verified" or bool(severe) or "cross_id_conflict" in r["marks"]
        flag_s = "、".join(FLAG_TYPES[f] for f in r["flags"])
        print(f"{r['key']:<24} {r['verdict']:<16} {flag_s or '-':<8} {cross_cell(r):<14} {hop_cell(r):<16} "
              f"{'；'.join(r['problems'] + r['notes'])}")
    counts = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    n_flag = sum(1 for r in results if set(r["flags"]) & SEVERE)
    n_cross = sum("cross_id_conflict" in r["marks"] for r in results)
    n_unrel = sum("reference_unreliable" in r["marks"] for r in results)
    print(f"\n共 {len(results)} 条：" + "；".join(f"{k} {v}" for k, v in sorted(counts.items())) + f"；撤稿/撤回 {n_flag}"
          + f"；跨 ID 冲突 {n_cross}" + (f"；参考文献不可靠 {n_unrel}" if a.hop else ""))
    if a.md:
        Path(a.md).write_text(to_markdown(results, a.hop), encoding="utf-8")
    if a.json:
        Path(a.json).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
