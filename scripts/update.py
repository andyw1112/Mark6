#!/usr/bin/env python3
"""Fetch latest Mark Six results and merge them into draws.txt.

Line format: 期數, 日期, 六個號碼, 特別號碼 | 備註(可選)
Existing lines (and their notes) are never overwritten; only new issues are added.
"""
import csv, gzip, io, json, os, re, sys, time, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "draws.txt"
KEEP = None   # None = 保留全部歷史（2017 起）；想限制就改做數字
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "text/html,application/json,text/csv,*/*;q=0.8",
      "Accept-Language": "zh-HK,zh;q=0.9,en;q=0.8"}
HKJC_HDR = {**UA, "Content-Type": "application/json", "Origin": "https://bet.hkjc.com",
            "Referer": "https://bet.hkjc.com/ch/marksix/results"}


def fetch(url, data=None, headers=None, timeout=20, tries=3):
    """GET/POST with retries (GitHub runners sometimes hit timeouts / rate limits)."""
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers or UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return raw
        except Exception as e:      # noqa: BLE001
            last = e
            print("  try %d/%d %s failed: %r" % (i + 1, tries, url.split("/")[2], e), file=sys.stderr)
            time.sleep(3 * (i + 1))
    raise last

QUERY = """query marksixResult($lastNDraw: Int, $drawType: LotteryDrawType) {
  lotteryDraws(lastNDraw: $lastNDraw, drawType: $drawType) {
    id year no drawDate snowballName_ch
    drawResult { drawnNo xDrawnNo }
  }
}"""


def from_hkjc(n=10):
    body = json.dumps({"operationName": "marksixResult", "query": QUERY,
                       "variables": {"lastNDraw": n, "drawType": "All"}}).encode()
    raw = fetch("https://info.cld.hkjc.com/graphql/base/", data=body, headers=HKJC_HDR, tries=1)
    payload = json.loads(raw)
    if payload.get("errors"):      # 2026-12：馬會 API 只接受白名單 query（WHITELIST_ERROR）
        raise RuntimeError("HKJC: %s" % payload["errors"][0].get("message"))
    return parse_hkjc(payload)


def parse_hkjc(payload):
    out = []
    for d in payload["data"]["lotteryDraws"]:
        res = d.get("drawResult")
        if not res or not res.get("drawnNo"):
            continue
        main = sorted(int(x) for x in res["drawnNo"])
        x = res.get("xDrawnNo")
        sp = int(x[0] if isinstance(x, list) else x)
        if len(main) != 6:
            continue
        issue = "%02d/%03d" % (int(d["year"]) % 100, int(d["no"]))
        out.append({"issue": issue, "date": str(d["drawDate"])[:10], "main": main, "sp": sp,
                    "note": (d.get("snowballName_ch") or "").strip()})
    return out


def from_fallback():
    html = fetch("https://lottery.hk/en/mark-six/results/", headers={**UA, "Referer": "https://lottery.hk/"}, tries=1).decode("utf-8", "ignore")
    return parse_lotteryhk(html)


def parse_lotteryhk(html):
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    out = []
    for m in re.finditer(r"(\d{2}/\d{3}) (\d{2})/(\d{2})/(\d{4}) ((?:\d{1,2} ){6}\d{1,2})(?!\d)", text):
        nums = [int(v) for v in m.group(5).split()]
        out.append({"issue": m.group(1), "date": "%s-%s-%s" % (m.group(4), m.group(3), m.group(2)),
                    "main": sorted(nums[:6]), "sp": nums[6], "note": ""})
    return out


RENAVON = "https://renavon.com/data/hkjc/hkjc_marksix_results/download/csv"


def from_renavon():
    return parse_renavon(fetch(RENAVON, timeout=40).decode("utf-8-sig", "ignore"))


def parse_renavon(text, recent=40):
    """HKJC results mirror (CSV): draw_year, draw_number_in_year, draw_date, ball_1..6, extra_ball, snowball_name_ch."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            if str(row.get("has_results", "1")).strip() not in ("1", "True", "true"):
                continue
            main = sorted(int(row["ball_%d" % i]) for i in range(1, 7))
            sp = int(row["extra_ball"])
            issue = "%02d/%03d" % (int(row["draw_year"]) % 100, int(row["draw_number_in_year"]))
            out.append({"issue": issue, "date": row["draw_date"][:10], "main": main, "sp": sp,
                        "note": (row.get("snowball_name_ch") or "").strip()})
        except (KeyError, ValueError, TypeError):
            continue
    out.sort(key=lambda d: d["date"], reverse=True)
    return out[:recent]


def line_of(d):
    s = "%s, %s, %s, %d" % (d["issue"], d["date"], " ".join(map(str, d["main"])), d["sp"])
    return s + (" | " + d["note"] if d["note"] else "")


def merge(existing_lines, new):
    have = {}
    for ln in existing_lines:
        m = re.match(r"\s*(\d{2}/\d{2,3})", ln)
        if m:
            have[m.group(1)] = ln.strip()
    added = []
    for d in new:
        if d["issue"] not in have:
            have[d["issue"]] = line_of(d)
            added.append(d["issue"])
    def key(ln):
        m = re.search(r"\d{4}-\d{2}-\d{2}", ln)
        return m.group(0) if m else ""
    lines = sorted(have.values(), key=key, reverse=True)
    if KEEP:
        lines = lines[:KEEP]
    return lines, added


NEXT_Q = """query nextDraw($n: Int) {
  lotteryDraws(lastNDraw: $n, drawType: All) {
    year no drawDate closeDate snowballName_ch
    lotteryPool { jackpot estimatedPrize }
  }
}"""


def to_int(v):
    try:
        v = int(float(v))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def fetch_next_hkjc(last_key):
    """Best-effort: look for a draw newer than the last known result."""
    body = json.dumps({"operationName": "nextDraw", "query": NEXT_Q.replace("drawType: All", "drawType: All"),
                       "variables": {"n": 5}}).encode()
    payload = json.loads(fetch("https://info.cld.hkjc.com/graphql/base/", data=body, headers=HKJC_HDR, tries=1))
    if payload.get("errors"):
        raise RuntimeError("HKJC: %s" % payload["errors"][0].get("message"))
    best = None
    for d in payload["data"]["lotteryDraws"]:
        key = (int(d["year"]) % 100, int(d["no"]))
        if key > last_key and (best is None or key < best[0]):
            best = (key, d)
    if not best:
        return None
    key, d = best
    pool = d.get("lotteryPool") or {}
    close = str(d.get("closeDate") or "")
    return {"issue": "%02d/%03d" % key, "date": str(d["drawDate"])[:10],
            "cutoff": close[11:16] if len(close) >= 16 else "21:15",
            "jackpot": to_int(pool.get("estimatedPrize")), "snowball": None,
            "snowballName": (d.get("snowballName_ch") or "").strip()}


def computed_next(lines):
    m = re.match(r"\s*(\d{2})/(\d{2,3}),\s*(\d{4})-(\d{2})-(\d{2})", lines[0])
    yy, no = int(m.group(1)), int(m.group(2))
    last = date(int(m.group(3)), int(m.group(4)), int(m.group(5)))
    nd = last + timedelta(days=1)
    while nd.weekday() not in (1, 3, 5):      # Tue, Thu, Sat
        nd += timedelta(days=1)
    if nd.year != last.year:
        yy, no = nd.year % 100, 0
    return {"issue": "%02d/%03d" % (yy, no + 1), "date": nd.isoformat(), "cutoff": "21:15",
            "jackpot": None, "snowball": None, "snowballName": ""}


def build_next(lines, prev):
    nxt = computed_next(lines)
    # 人手改過嘅下期資料（"manual": true）：同一期就照留，唔好用推算日期覆蓋（例如金多寶改期、停攪）
    # 亦包括期數唔同嘅情況（例如跨年 27/001、停攪改期）：只要嗰期仲未攪（draws 入面未有）而且日期喺最新一期之後，就照留
    if prev and prev.get("manual"):
        drawn = {l.split(",")[0].strip() for l in lines if re.match(r"\s*\d{2}/\d", l)}
        m0 = re.match(r"\s*\d{2}/\d{2,3},\s*(\d{4}-\d{2}-\d{2})", lines[0])
        last_date = m0.group(1) if m0 else ""
        if prev.get("issue") == nxt["issue"] or (
                prev.get("issue") not in drawn and str(prev.get("date", "")) > last_date):
            print("keeping manual next-draw info:", prev)
            return prev
    m = re.match(r"\s*(\d{2})/(\d{2,3})", lines[0])
    try:
        got = fetch_next_hkjc((int(m.group(1)), int(m.group(2))))
        if got:
            nxt.update({k: v for k, v in got.items() if v not in (None, "")})
            print("next draw from HKJC:", got)
    except Exception as e:
        print("next-draw lookup failed: %r" % (e,), file=sys.stderr)
    # keep old jackpot only if it is still the same draw
    if prev and prev.get("issue") == nxt["issue"]:
        for k in ("jackpot", "snowball", "snowballName"):
            if nxt.get(k) in (None, "") and prev.get(k) not in (None, ""):
                nxt[k] = prev[k]
    stamp = (datetime.now(timezone(timedelta(hours=8)))).date().isoformat()
    base = {k: v for k, v in (prev or {}).items() if k != "updated"}
    nxt["updated"] = prev["updated"] if prev and base == nxt else stamp
    return nxt


def read_prev(text):
    m = re.search(r"^#\s*next\s*(\{.*\})\s*$", text, re.M)
    try:
        return json.loads(m.group(1)) if m else None
    except ValueError:
        return None


def main():
    new = []
    # 2026-12-04：GitHub runner 上 HKJC 回 WHITELIST_ERROR、lottery.hk timeout；renavon（HKJC 結果 CSV，約翌日更新）用得
    for name, fn in (("renavon", from_renavon), ("HKJC", from_hkjc), ("lottery.hk", from_fallback)):
        try:
            new = fn()
            if new:
                print("source:", name, "->", len(new), "draws")
                break
        except Exception as e:
            print("source %s failed: %r" % (name, e), file=sys.stderr)
    if not new:
        # 唔好令成個 job 變紅：出 warning，下一次排程再試（STRICT=1 先會報錯）
        print("::warning::no results from any source (HKJC / lottery.hk / renavon) — will retry next schedule")
        if os.environ.get("STRICT") == "1":
            sys.exit(1)
        return
    text = DATA.read_text(encoding="utf-8") if DATA.exists() else ""
    lines, added = merge(text.splitlines(), new)
    nxt = build_next(lines, read_prev(text))
    content = "# next " + json.dumps(nxt, ensure_ascii=False, separators=(",", ":")) + "\n" + "\n".join(lines) + "\n"
    if content == text:
        print("no change")
        return
    DATA.write_text(content, encoding="utf-8")
    print("added:", ", ".join(added) if added else "(none, next-draw info updated)")


if __name__ == "__main__":
    main()
