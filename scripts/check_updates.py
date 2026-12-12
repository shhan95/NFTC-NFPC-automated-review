import hashlib
import json
import os
import random
import re
import unicodedata
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

KST = timezone(timedelta(hours=9))
NOW = lambda: datetime.now(KST)
TODAY = NOW().strftime("%Y-%m-%d")

LAWGO_OC = os.getenv("LAWGO_OC", "").strip()

ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "").strip()

LAW_SEARCH_URL = "https://www.law.go.kr/DRF/lawSearch.do"
LAW_SERVICE_URL = "https://www.law.go.kr/DRF/lawService.do"

# 💡 대기 시간을 조금 줄였습니다 (12->10초, 재시도 3->2번)
TIMEOUT = int(os.getenv("LAWGO_TIMEOUT", "10"))
MAX_RETRIES = int(os.getenv("LAWGO_MAX_RETRIES", "2"))
REQUEST_GAP = float(os.getenv("LAWGO_REQUEST_GAP", "2.0"))

# 💡 연속 에러 추적용 변수 (5번 연속 실패 시 즉시 종료)
CONSECUTIVE_ERRORS = 0
MAX_CONSECUTIVE_ERRORS = 5

def load_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default

def save_json(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()

def normalize_date(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}.{s[4:6]}.{s[6:8]}"
    return s

def normalize_text(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "")

def backoff(attempt: int) -> None:
    base = 0.5 * (2 ** (attempt - 1))
    time.sleep(base + random.random() * 0.35)

def http_get_json(url: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    global CONSECUTIVE_ERRORS
    if CONSECUTIVE_ERRORS >= MAX_CONSECUTIVE_ERRORS:
        return None # 서버 이상 시 빠른 포기

    query = urllib.parse.urlencode(params, doseq=False, safe="")
    req_url = f"{url}?{query}"

    headers = {
        "Accept": "application/json,*/*;q=0.8",
        "User-Agent": "NFPC-NFTC-Monitor/2.0",
    }

    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(req_url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                if not raw:
                    raise ValueError("empty response")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("expected JSON object")
                CONSECUTIVE_ERRORS = 0
                return parsed
        except Exception:
            if attempt >= MAX_RETRIES:
                CONSECUTIVE_ERRORS += 1
                return None
            backoff(attempt)
    return None

def to_dict_list(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        return [value]
    return []

def extract_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    top = payload.get("AdmRulSearch") or payload.get("admrulSearch")
    if isinstance(top, dict):
        candidates.extend(to_dict_list(top.get("admrul")))

    for key in ("admrul", "items", "results", "law"):
        candidates.extend(to_dict_list(payload.get(key)))

    uniq: List[Dict[str, Any]] = []
    seen = set()
    for item in candidates:
        sig = sha256_text(json.dumps(item, ensure_ascii=False, sort_keys=True))
        if sig in seen:
            continue
        seen.add(sig)
        uniq.append(item)
    return uniq

STANDARD_CODE = re.compile(r"(?<![A-Z0-9])(NFPC|NFTC)[\s_\-]*([0-9]{3}[A-Z]?)(?![A-Z0-9])", re.I)


def identity_text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def title_identity(item: Dict[str, Any]) -> Tuple[str, set]:
    title = identity_text(item.get("행정규칙명") or item.get("법령명한글") or item.get("법령명"))
    codes = {f"{m[1].upper()}_{m[2].upper()}" for m in STANDARD_CODE.finditer(title)}
    bare = STANDARD_CODE.sub("", title)
    bare = re.sub(r"\(\s*\)|\[\s*\]", "", bare)
    return re.sub(r"\s+", "", bare), codes


def item_seq(item: Dict[str, Any]) -> str:
    return str(item.get("행정규칙일련번호") or item.get("법령일련번호") or "").strip()


def match_standard(items: List[Dict[str, Any]], std: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    expected = str(std.get("code") or "").upper()
    expected_title, _ = title_identity({"행정규칙명": std.get("title")})
    exact = []
    for item in items:
        title, codes = title_identity(item)
        # An explicit but different code is a hard rejection, even for the same title.
        if not expected_title or title != expected_title or (codes and codes != {expected}):
            continue
        if not re.fullmatch(r"[0-9]+", item_seq(item)):
            continue
        exact.append(item)
    if not exact:
        return None, "기준 번호와 명칭이 일치하는 문서를 찾지 못했습니다."
    # The API is restricted to current documents. Do not guess between separate rule families.
    families = {str(item.get("행정규칙ID")) for item in exact if item.get("행정규칙ID")}
    if len(families) > 1:
        return None, "일치하는 문서가 여러 종류여서 원문 확인이 필요합니다."
    if len({item_seq(item) for item in exact}) == 1:
        return exact[0], ""
    def version(item: Dict[str, Any]) -> Tuple[str, str]:
        return (normalize_date(item.get("시행일자")),
                normalize_date(item.get("발령일자") or item.get("공포일자")))
    # Multiple versions are rankable only inside one verified rule family with dates.
    if not families or any(not item.get("행정규칙ID") or not all(version(item)) for item in exact):
        return None, "일치하는 문서가 여러 건이어서 원문 확인이 필요합니다."
    ranked = sorted(exact, key=version, reverse=True)
    newest = [item for item in ranked if version(item) == version(ranked[0])]
    if len({item_seq(item) for item in newest}) != 1:
        return None, "발령일과 시행일이 같은 복수 문서가 검색되었습니다."
    return newest[0], ""


def official_url(seq: str) -> str:
    # Use a public permalink instead of an API link that might carry request credentials.
    if re.fullmatch(r"[0-9]+", seq):
        return f"https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq={seq}"
    return ""


def build_snapshot(std: Dict[str, Any], item: Optional[Dict[str, Any]], error: str = "", status: str = "ERROR") -> Dict[str, Any]:
    now = NOW().isoformat(timespec="seconds")
    if error or not item:
        return {
            "code": std.get("code"),
            "title": std.get("title"),
            "status": status,
            "checkedAt": now,
            "error": error,
            "seq": "",
            "noticeNo": "",
            "announceDate": "",
            "effectiveDate": "",
            "revisionType": "",
            "htmlUrl": "",
            "sourceHash": "",
        }

    content = {k: v for k, v in item.items()
               if k not in {"id", "@id", "행정규칙상세링크", "법령상세링크", "상세링크"}}
    source_hash = sha256_text(json.dumps(content, ensure_ascii=False, sort_keys=True))
    seq = item_seq(item)
    html_url = official_url(seq)

    return {
        "code": std.get("code"),
        "title": std.get("title"),
        "status": "FOUND",
        "identityVerified": True,
        "checkedAt": now,
        "error": "",
        "seq": seq,
        "noticeNo": str(item.get("공포번호") or item.get("발령번호") or ""),
        "announceDate": normalize_date(item.get("공포일자") or item.get("발령일자")),
        "effectiveDate": normalize_date(item.get("시행일자")),
        "revisionType": str(item.get("제개정구분명") or item.get("제개정구분") or ""),
        "htmlUrl": str(html_url),
        "sourceHash": source_hash,
    }

def fetch_standard(std: Dict[str, Any]) -> Dict[str, Any]:
    query = (std.get("query") or std.get("title") or "").strip()
    if not query:
        return build_snapshot(std, None, error="empty query")

    params = {
        "OC": LAWGO_OC,
        "target": "admrul",
        "type": "JSON",
        "query": query,
        "nw": "1",
        "search": "1",
        "display": "100",
    }
    payload = http_get_json(LAW_SEARCH_URL, params)
    if payload is None:
        return build_snapshot(std, None, error="법제처 API 응답을 받지 못했습니다.")

    items = extract_items(payload)
    if not items and not any(isinstance(payload.get(k), dict) for k in ("AdmRulSearch", "admrulSearch")):
        return build_snapshot(std, None, error="법제처 API 응답 형식을 확인할 수 없습니다.")
    best, reason = match_standard(items, std)
    code_query = str(std.get("code") or "").replace("_", " ")
    # When title search returns only similarly named documents, search the code too.
    # Try a second query only on no match, never to hide an ambiguous or failed result.
    if best is None and reason.startswith("기준 번호와 명칭") and code_query and code_query != query:
        time.sleep(REQUEST_GAP)
        alternate = http_get_json(LAW_SEARCH_URL, {**params, "query": code_query})
        if alternate is None:
            return build_snapshot(std, None, error="기준 번호로 재조회하는 중 법제처 API 응답을 받지 못했습니다.")
        alternative_items = extract_items(alternate)
        if not alternative_items and not any(isinstance(alternate.get(k), dict) for k in ("AdmRulSearch", "admrulSearch")):
            return build_snapshot(std, None, error="기준 번호 재조회 응답 형식을 확인할 수 없습니다.")
        best, reason = match_standard(alternative_items, std)
    if best is None:
        return build_snapshot(std, None, error=reason, status="NOT_FOUND")
    return build_snapshot(std, best)

def fetch_revision_reason(seq: str) -> str:
    if not seq:
        return ""
    
    params = {
        "OC": LAWGO_OC,
        "target": "admrul",
        "type": "JSON",
        "ID": seq
    }
    
    payload = http_get_json(LAW_SERVICE_URL, params)
    if not payload:
        return "상세 내용을 불러오지 못했습니다."
    
    try:
        adm_rul = payload.get("AdmRul", {})
        reason = adm_rul.get("제개정이유", "")
        if reason:
            reason = reason.replace("<![CDATA[", "").replace("]]>", "").strip()
            return reason
    except Exception:
        pass
        
    return "별도의 개정이유가 제공되지 않았습니다. 상세 링크를 확인해주세요."

VERSION_FIELDS = ("noticeNo", "announceDate", "effectiveDate", "revisionType")


def last_verified(prev: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    prev = prev or {}
    if prev.get("status") == "FOUND" and prev.get("identityVerified") is True:
        return {key: prev.get(key, "") for key in (*VERSION_FIELDS, "seq", "sourceHash", "checkedAt", "htmlUrl")}
    return prev.get("lastVerified") or {}


def diff_changed(prev: Optional[Dict[str, Any]], cur: Dict[str, Any]) -> Tuple[str, List[str]]:
    if cur["status"] != "FOUND":
        return "", []
    baseline = last_verified(prev)
    if not baseline:
        return "", []  # Initial verification is not evidence of a new publication.
    if cur.get("seq") != baseline.get("seq"):
        fields = [k for k in VERSION_FIELDS if (baseline.get(k) or "") != (cur.get(k) or "")]
        if fields and cur.get("noticeNo") and cur.get("effectiveDate"):
            return "VERSION_CHANGE", ["seq", *fields]
        return "REVIEW", ["seq"]
    fields = [k for k in VERSION_FIELDS if (baseline.get(k) or "") != (cur.get(k) or "")]
    if fields:
        return "REVIEW", fields
    if baseline.get("sourceHash") and cur.get("sourceHash") != baseline["sourceHash"]:
        return "REVIEW", ["sourceHash"]
    return "", []


def process_scope(scope: str, standards_file: str, prev_scope: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
    standards = [s for s in load_json(standards_file, {"items": []}).get("items", []) if s.get("code")]
    latest: Dict[str, Any] = {}
    changes: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    stats = {"total": len(standards), "found": 0, "notFound": 0, "error": 0, "skipped": 0, "changed": 0, "review": 0}
    for std in standards:
        code = std["code"]
        prev = prev_scope.get(code)
        halted = CONSECUTIVE_ERRORS >= MAX_CONSECUTIVE_ERRORS
        if halted:
            cur = build_snapshot(std, None, error="연속 응답 실패로 이번 실행에서 조회하지 못했습니다.", status="SKIPPED")
        else:
            cur = fetch_standard(std)
        stat_key = {"FOUND":"found", "NOT_FOUND":"notFound", "ERROR":"error", "SKIPPED":"skipped"}[cur["status"]]
        stats[stat_key] += 1
        kind, fields = diff_changed(prev, cur)
        record = {
            "scope": scope, "code": code, "title": std.get("title", ""), "status": cur["status"],
            "revisionType": cur.get("revisionType", ""), "announceDate": cur.get("announceDate", ""),
            "effectiveDate": cur.get("effectiveDate", ""), "changedFields": fields, "url": cur.get("htmlUrl", "")
        }
        if cur["status"] != "FOUND":
            prior = last_verified(prev)
            if prior:
                cur["lastVerified"] = prior
            checks.append({**record, "kind": "LOOKUP", "reason": cur["error"]})
        elif kind == "REVIEW":
            stats["review"] += 1
            checks.append({**record, "kind": kind, "reason": "검색 결과가 달라져 공식 원문 대조가 필요합니다. 개정으로 집계하지 않았습니다."})
        elif kind == "VERSION_CHANGE":
            stats["changed"] += 1
            changes.append({**record, "kind": kind, "reason": fetch_revision_reason(cur["seq"])})
            time.sleep(REQUEST_GAP)
        latest[code] = cur
        print(f"[{scope}] {code}: {cur['status']}")
        if not halted:
            time.sleep(REQUEST_GAP)
    return latest, changes, checks, stats


def post_webhook(record: Dict[str, Any]) -> None:
    if not ALERT_WEBHOOK_URL:
        print("\n⚠️ 알림 실패: 깃허브 Secret에 'ALERT_WEBHOOK_URL'이 없습니다!")
        return
        
    target_url = ALERT_WEBHOOK_URL
    if target_url.endswith("/slack"):
        target_url = target_url[:-6]

    payload_dict = {
        "content": f"🔔 **[{record['date']}]** 점검 결과: **{record['result']}** ({record['summary']})"
    }

    if record.get("changes"):
        embeds = []
        for c in record["changes"]:
            color_code = 16711680 if c["status"] == "ERROR" else 3447003
            
            reason_text = c.get('reason', '')
            if not reason_text:
                reason_text = "별도의 개정이유가 제공되지 않았습니다." if c["status"] != "ERROR" else "API 수집 오류"
            
            embed = {
                "title": f"[{c['scope']}] {c['title']}",
                "color": color_code,
                "fields": [
                    {"name": "코드", "value": c.get('code', '-'), "inline": True},
                    {"name": "상태", "value": c.get('status', '-'), "inline": True},
                    {"name": "개정유형", "value": (c.get('revisionType') or '-'), "inline": True},
                    {"name": "시행일", "value": (c.get('effectiveDate') or '-'), "inline": True},
                    {"name": "💡 개정이유 / 비고", "value": reason_text[:1024]}
                ]
            }
            if c.get("url"):
                embed["url"] = c["url"]
                
            embeds.append(embed)
            
        payload_dict["embeds"] = embeds[:10]
        
        if len(record["changes"]) > 10:
            payload_dict["content"] += f"\n*(총 {len(record['changes'])}건의 변경이 감지되었습니다. 10건만 표시되며, 상세 내용은 대시보드를 확인하세요.)*"

    payload = json.dumps(payload_dict, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        target_url,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Mozilla/5.0"
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=8).read()
        print("\n🔔 디스코드 알림 전송 성공!")
    except Exception as e:
        print(f"\n❌ 디스코드 알림 전송 실패: {type(e).__name__}")

def main() -> None:
    if not LAWGO_OC:
        raise SystemExit("ENV LAWGO_OC is empty. Set GitHub Secret 'LAWGO_OC'.")
    data = load_json("data.json", {"lastRun": None, "records": []})
    snapshot = load_json("snapshot.json", {"nfpc": {}, "nftc": {}})

    nfpc_latest, nfpc_changes, nfpc_checks, nfpc_stats = process_scope("NFPC", "standards_nfpc.json", snapshot.get("nfpc", {}))
    nftc_latest, nftc_changes, nftc_checks, nftc_stats = process_scope("NFTC", "standards_nftc.json", snapshot.get("nftc", {}))

    all_changes = nfpc_changes + nftc_changes
    
    checks = nfpc_checks + nftc_checks
    totals = {key: nfpc_stats[key] + nftc_stats[key] for key in nfpc_stats}
    incomplete = totals["total"] - totals["found"]
    state = []
    if incomplete:
        state.append("일부 조회 미확인")
    if totals["review"]:
        state.append("원문 대조 필요")
    state.append("공식 버전 변경 감지" if all_changes else
                 "확인된 항목에서 변경 미감지" if totals["found"] else "변경 여부 확인 불가")
    result = " · ".join(state)
    summary = (
        f"확인 {totals['found']}/{totals['total']} · 미확인 {incomplete} "
        f"(일치 문서 없음 {totals['notFound']}, 조회 오류 {totals['error']}, 미조회 {totals['skipped']}) "
        f"· 버전 변경 {len(all_changes)} · 원문 대조 {totals['review']}"
    )

    record = {
        "date": TODAY,
        "checkedAt": NOW().isoformat(timespec="seconds"),
        "scope": "NFPC/NFTC",
        "result": result,
        "summary": summary,
        "stats": {"nfpc": nfpc_stats, "nftc": nftc_stats},
        "changes": all_changes,
        "checks": checks,
    }

    records = data.get("records", [])
    if records and records[0].get("date") == TODAY:
        records[0] = record
    else:
        records.insert(0, record)

    data["lastRun"] = NOW().isoformat(timespec="seconds")
    data["records"] = records[:365]

    snapshot["nfpc"] = nfpc_latest
    snapshot["nftc"] = nftc_latest

    save_json("data.json", data)
    save_json("snapshot.json", snapshot)

    short = f"\n[{TODAY}] {result} - {summary}"
    print(short)
    
    if all_changes:
        for c in all_changes:
            print(f"\n[{c['scope']}] {c['title']} ({c['revisionType']})")
            if c.get("reason"):
                print(f"💡 개정이유: {c['reason'][:200]}...")

    post_webhook(record)

if __name__ == "__main__":
    main()
