import difflib
import html
from html.parser import HTMLParser
import hashlib
import json
import os
import random
import re
import unicodedata
import time
import urllib.error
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
TIMEOUT = int(os.getenv("LAWGO_TIMEOUT", "20"))
MAX_RETRIES = int(os.getenv("LAWGO_MAX_RETRIES", "2"))
REQUEST_GAP = max(2.0, float(os.getenv("LAWGO_REQUEST_GAP", "2.5")))
MAX_ROUNDS = max(1, min(8, int(os.getenv("LAWGO_MAX_ROUNDS", "5"))))
RETRY_PAUSE = max(10.0, float(os.getenv("LAWGO_RETRY_PAUSE", "25")))
LAST_REQUEST = None
LAST_ERROR = ""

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
    global CONSECUTIVE_ERRORS, LAST_REQUEST, LAST_ERROR
    if CONSECUTIVE_ERRORS >= MAX_CONSECUTIVE_ERRORS:
        LAST_ERROR = "연속 실패로 이번 회차 API 호출 중단"
        return None
    req_url = f"{url}?{urllib.parse.urlencode(params, doseq=False, safe='')}"
    headers = {"Accept": "application/json,*/*;q=0.8",
               "User-Agent": "NFPC-NFTC-Monitor/3.0"}
    for attempt in range(1, MAX_RETRIES + 1):
        if LAST_REQUEST is not None:
            time.sleep(max(0, REQUEST_GAP - (time.monotonic() - LAST_REQUEST)))
        started = time.monotonic()
        content_type = ""
        http_status = ""
        try:
            req = urllib.request.Request(req_url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                http_status = resp.status
                content_type = str(resp.headers.get("Content-Type", "")).split(";")[0][:80]
                raw = resp.read().decode("utf-8", errors="strict")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("Not an object")
                # Provider error envelopes often return HTTP 200. Do not count those as successful requests.
                if url == LAW_SEARCH_URL:
                    if not any(isinstance(parsed.get(k),dict) for k in ("AdmRulSearch","admrulSearch")):
                        raise ValueError("Unexpected provider search response")
                else:
                    # The public service does not guarantee one JSON wrapper spelling.
                    # Accept only a response carrying documented identity fields; the caller
                    # must still check the exact requested seq and standard identity.
                    if not find_values(parsed,"행정규칙일련번호") or not find_values(parsed,"행정규칙명"):
                        raise ValueError("Missing provider detail identity")
                CONSECUTIVE_ERRORS = 0
                LAST_ERROR = ""
                return parsed
        except urllib.error.HTTPError as exc:
            http_status = exc.code
            LAST_ERROR = f"HTTP {exc.code}"
            # A provider quota/auth rejection must not be hammered.
            if exc.code in (401, 403, 429):
                CONSECUTIVE_ERRORS = MAX_CONSECUTIVE_ERRORS
                print(f"LAWGO {LAST_ERROR}; pausing this round", flush=True)
                return None
        except Exception as exc:
            LAST_ERROR = type(exc).__name__
        finally:
            LAST_REQUEST = time.monotonic()
        # Do not print URL, response body, exception text, credential, or webhook URL.
        print(f"LAWGO request error={LAST_ERROR}; status={http_status or '-'}; content-type={content_type or '-'}; elapsed={time.monotonic()-started:.1f}s; attempt={attempt}", flush=True)
        if attempt < MAX_RETRIES:
            backoff(attempt)
    CONSECUTIVE_ERRORS += 1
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
        return build_snapshot(std, None, error="법제처 API 응답 실패 (" + (LAST_ERROR or "원인 미분류") + ")")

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
            return build_snapshot(std, None, error="기준 번호 재조회 실패 (" + (LAST_ERROR or "원인 미분류") + ")")
        alternative_items = extract_items(alternate)
        if not alternative_items and not any(isinstance(alternate.get(k), dict) for k in ("AdmRulSearch", "admrulSearch")):
            return build_snapshot(std, None, error="기준 번호 재조회 응답 형식을 확인할 수 없습니다.")
        best, reason = match_standard(alternative_items, std)
    if best is None:
        return build_snapshot(std, None, error=reason, status="NOT_FOUND")
    return build_snapshot(std, best)

def find_values(obj: Any, key: str) -> List[Any]:
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                found.append(v)
            else:
                found.extend(find_values(v, key))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(find_values(v, key))
    return found


def text_values(value: Any) -> List[str]:
    if isinstance(value, str):
        text = html.unescape(value.replace("<![CDATA[", "").replace("]]>", ""))
        text = re.sub(r"<(?:br|/p|/div|/li|/tr)\b[^>]*>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        return [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    if isinstance(value, list):
        return [line for item in value for line in text_values(item)]
    if isinstance(value, dict):
        # Only textual children of a requested official body field. Never include URLs or metadata.
        return [line for k,v in value.items() if "링크" not in k and "URL" not in k.upper()
                for line in text_values(v)]
    return []


def deduplicate_reason(reason: str) -> str:
    # Official API sometimes includes the same whole reason block in multiple fields.
    # Never deduplicate individual lines: repeated statutory wording may be intentional.
    lines = [line.strip() for line in reason.splitlines() if line.strip()]
    if not lines:
        return ""
    for width in range(1, len(lines)//2 + 1):
        if len(lines) % width == 0 and lines == lines[:width] * (len(lines)//width):
            return "\n".join(lines[:width])
    return "\n".join(lines)


# Independently observed in the official law.go.kr fire-standards collection.
# This is a candidate lookup route, not evidence of an amendment by itself.
# Never use it for another notice/edition or to override a newer search result.
OFFICIAL_VERSION_HINTS = {
    "NFTC_505": {
        "seq": "2100000290944", "aliases": ("2100000290482",),
        "noticeNo": "2026-68", "announceDate": "2026.12.24",
        "effectiveDate": "2026.12.24", "revisionType": "일부개정",
    },
}


def detail_identity_metadata(doc: Dict[str, Any], std: Dict[str, Any]) -> Dict[str, Any]:
    # Read only the official header. Statutory prose may refer to unrelated notices.
    for header in find_values(doc, "행정규칙기본정보"):
        if not isinstance(header, dict):
            continue
        title, codes = title_identity(header)
        if title != title_identity({"행정규칙명": std["title"]})[0] or codes != {std["code"]}:
            continue
        def date(key):
            raw = str(header.get(key) or "").strip()
            digits = re.sub(r"[^0-9]", "", raw)
            return normalize_date(digits) if len(digits) == 8 else ""
        notice = str(header.get("발령번호") or header.get("공포번호") or "").strip()
        notice_match = re.fullmatch(r"(?:제\s*)?(\d{4}-\d+)(?:호)?", notice)
        return {
            "noticeNo": notice_match[1] if notice_match else "",
            "announceDate": date("발령일자") or date("공포일자"),
            "effectiveDate": date("시행일자"),
            "revisionType": str(header.get("제개정구분명") or header.get("제개정구분") or ""),
        }
    return {}


def fetch_version_detail(seq: str, std: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not re.fullmatch(r"[0-9]+", str(seq or "")):
        return None
    payload = http_get_json(LAW_SERVICE_URL, {"OC":LAWGO_OC, "target":"admrul", "type":"JSON", "ID":seq})
    # Search the entire response, then validate exact identity before using any text.
    doc = payload
    if not isinstance(doc, dict):
        return None
    ids = {str(x).strip() for x in find_values(doc, "행정규칙일련번호") if isinstance(x,(str,int))}
    titles = find_values(doc, "행정규칙명")
    expected_title, _ = title_identity({"행정규칙명":std["title"]})
    good = any(title_identity({"행정규칙명":t})[0] == expected_title
               and title_identity({"행정규칙명":t})[1] in (set(), {std["code"]})
               for t in titles if isinstance(t,str))
    if ids != {str(seq)} or not good:
        return None
    body = [line for value in find_values(doc, "조문내용") for line in text_values(value)]
    for key in ("부칙내용", "별표내용"):
        for value in find_values(doc, key):
            body.extend(text_values(value))
    reasons = []
    for key in ("제개정이유내용", "제개정이유", "개정문내용", "제개정문"):
        for value in find_values(doc,key):
            reasons.extend(text_values(value))
    return {"body":body, "reason":deduplicate_reason("\n".join(reasons))[:3000], "metadata":detail_identity_metadata(doc,std)}


def compare_details(before: List[str], after: List[str]) -> List[Dict[str,str]]:
    blocks = []
    for op, i, j, a, b in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        old = "\n".join(before[i:j])
        new = "\n".join(after[a:b])
        # Long single-line clauses: keep the actual changed region rather than an irrelevant leading excerpt.
        if len(old) > 760 or len(new) > 760:
            prefix = 0
            while prefix < min(len(old),len(new)) and old[prefix] == new[prefix]:
                prefix += 1
            start = max(0,prefix-120)
            old = ("… " if start else "") + old[start:start+740] + (" …" if len(old)>start+740 else "")
            new = ("… " if start else "") + new[start:start+740] + (" …" if len(new)>start+740 else "")
        blocks.append({"type":{"insert":"추가","delete":"삭제","replace":"변경"}[op],
                       "before":old or "(없음)", "after":new or "(없음)"})
    return blocks


def revision_reason_url(seq: str) -> str:
    if not re.fullmatch(r"[0-9]+", str(seq or "")):
        return ""
    return f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={seq}&chrClsCd=&urlMode=admRulRvsInfoR"


class RevisionText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden += 1
        if not self.hidden and tag in ("br","p","div","li","tr","h1","h2","h3","h4","section"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.hidden:
            self.hidden -= 1
        if not self.hidden and tag in ("p","div","li","tr","section"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def parse_revision_reason(source: str, change: Dict[str, Any]) -> str:
    # Public reason pages may be wrappers, failures, or historic versions.
    # Require the named code, exact title, notice/date and actual reason section.
    parser = RevisionText()
    try:
        parser.feed(source)
    except Exception:
        return ""
    raw = "".join(parser.parts)
    norm = unicodedata.normalize("NFKC", raw)
    compact = re.sub(r"\s+", "", norm)
    expected_title = re.sub(r"\s+", "", str(change.get("title","")))
    code = change.get("code","").replace("_","")
    # Exact suffix boundary prevents 103A being mistaken for 103.
    if not re.search(re.escape(code)+r"(?![0-9A-Z])",compact):
        return ""
    notice = str(change.get("noticeNo",""))
    if not expected_title or expected_title not in compact or code not in compact or not notice or notice not in compact:
        return ""
    date = normalize_date(change.get("effectiveDate"))
    m = re.fullmatch(r"(\d{4})\.(\d{2})\.(\d{2})",date)
    if not m:
        return ""
    date_pattern = r"시행\s*"+m[1]+r"\s*\.\s*0?"+str(int(m[2]))+r"\s*\.\s*0?"+str(int(m[3]))+r"\s*\."
    if not re.search(date_pattern,norm):
        return ""
    # Take text below the real diamond-marked reason heading; a navigation label alone is insufficient.
    marker = re.search(r"[◇◆]\s*제(?:정)?\s*[ㆍᆞ·.]?\s*개정\s*이유",norm)
    if not marker:
        return ""
    result = norm[marker.start():]
    result = re.split(r"(?m)^\s*(?:개정문\s*보기|개정문\s*다운로드|개인정보처리방침|저작권정책|국가법령정보센터\s*이용안내|닫기)\s*$",result,maxsplit=1)[0]
    result = "\n".join(" ".join(line.split()) for line in result.splitlines() if line.strip())
    return deduplicate_reason(result)[:4000] if len(result) > 35 else ""


def fetch_revision_reason(change: Dict[str, Any]) -> str:
    url = revision_reason_url(change.get("seq",""))
    if not url or not change.get("noticeNo"):
        return ""
    try:
        req = urllib.request.Request(url,headers={"User-Agent":"NFPC-NFTC-Monitor/3.0","Accept":"text/html"})
        with urllib.request.urlopen(req,timeout=TIMEOUT) as resp:
            dest = urllib.parse.urlparse(resp.geturl())
            if dest.scheme != "https" or dest.hostname != "www.law.go.kr" or urllib.parse.parse_qs(dest.query).get("admRulSeq") != [str(change["seq"])]:
                return ""
            charset = resp.headers.get_content_charset() or "utf-8"
            source = resp.read(2_500_000).decode(charset,errors="replace")
        return parse_revision_reason(source,change)
    except Exception as exc:
        print(f"[{change.get('code','')}] 제·개정이유 페이지 조회 실패: {type(exc).__name__}",flush=True)
        return ""


def enrich_change(change: Dict[str, Any]) -> Dict[str, Any]:
    std = {"code":change["code"],"title":change["title"]}
    change["reasonUrl"] = revision_reason_url(change.get("seq",""))
    # Official amendment reason is independent of availability of the two clause bodies.
    old = fetch_version_detail(change.get("previousSeq",""),std)
    new = fetch_version_detail(change.get("seq",""),std)
    reason = deduplicate_reason((new or {}).get("reason") or "")
    if reason:
        change.update(officialReason=reason,reasonStatus="CONFIRMED",reasonSource="OFFICIAL_API")
    elif not change.get("officialReason") or change.get("reasonSource") == "USER_SCREENSHOT":
        reason = fetch_revision_reason(change)
        if reason:
            change.update(officialReason=reason,reasonStatus="CONFIRMED",reasonSource="OFFICIAL_PAGE")
        elif not change.get("officialReason"):
            change["reasonStatus"] = "PENDING"
    if not old or not new or not old["body"] or not new["body"]:
        if change.get("detailStatus") not in ("COMPARED","NO_TEXT_DIFF"):
            change["detailStatus"] = "PENDING"
            change["reason"] = "개정 전·후 조문 원문 조회 대기. 공식 제·개정이유는 별도로 표시합니다."
        print(f"[{change['code']}] detail: 이전본문={'OK' if old and old['body'] else '미확인'}; 신규본문={'OK' if new and new['body'] else '미확인'}; 제개정이유={change.get('reasonStatus','PENDING')}",flush=True)
        return change
    blocks = compare_details(old["body"],new["body"])
    change["detailStatus"] = "COMPARED" if blocks else "NO_TEXT_DIFF"
    change["detailCount"] = len(blocks)
    change["detail"] = blocks[:12]
    change["reason"] = ("공식 이전·신규 조문 비교 결과의 일부 변경 구간 미리보기입니다. 변경 조문 전체 목록이 아닙니다." if blocks else "제공된 조문·부칙·별표 내용에는 차이가 없습니다.") + "\n이미지·첨부파일 변경은 공식 원문에서 별도 확인하세요."
    return change


VERSION_FIELDS = ("noticeNo", "announceDate", "effectiveDate", "revisionType")


def last_verified(prev: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    prev = prev or {}
    if prev.get("versionConflict") and prev.get("lastVerified"):
        return prev["lastVerified"]
    if prev.get("status") == "FOUND" and prev.get("identityVerified") is True:
        return {key: prev.get(key, "") for key in (*VERSION_FIELDS, "seq", "sourceHash", "checkedAt", "htmlUrl")}
    return prev.get("lastVerified") or {}


def older_version(baseline: Dict[str, Any], cur: Dict[str, Any]) -> bool:
    """Reject backwards dated versions, not merely a smaller arbitrary sequence number."""
    if not baseline or not cur.get("seq") or cur.get("seq") == baseline.get("seq"):
        return False
    dates = [(normalize_date(baseline.get(k)), normalize_date(cur.get(k))) for k in ("announceDate","effectiveDate")]
    pairs = [(a,b) for a,b in dates if re.fullmatch(r"\d{4}\.\d{2}\.\d{2}",a) and re.fullmatch(r"\d{4}\.\d{2}\.\d{2}",b)]
    return bool(pairs) and all(b <= a for a,b in pairs) and any(b < a for a,b in pairs)


def matches_hint_version(row: Dict[str, Any], hint: Dict[str, Any]) -> bool:
    return all(row.get(k) == hint[k] for k in ("noticeNo", "announceDate", "effectiveDate")) and row.get("revisionType") in ("", None, hint["revisionType"])


def recover_official_version(std: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    hint = OFFICIAL_VERSION_HINTS.get(std["code"])
    if not hint or current.get("status") != "FOUND":
        return current
    if current.get("seq") == hint["seq"] and matches_hint_version(current, hint):
        return current
    # A later/different same-day edition is never replaced by a fixed hint.
    dates = ("announceDate", "effectiveDate")
    stale = all(current.get(k) and current[k] <= hint[k] for k in dates) and any(current[k] < hint[k] for k in dates)
    alias = current.get("seq") in hint["aliases"] and matches_hint_version(current, hint)
    if not (stale or alias):
        return current
    detail = fetch_version_detail(hint["seq"], std)
    if not detail or not detail.get("body") or not matches_hint_version(detail.get("metadata", {}), hint):
        return current
    # Store a real, exact official document lookup, not a guessed replacement.
    row = build_snapshot(std, {"행정규칙명": std["title"] + " (" + std["code"].replace("_"," ") + ")",
                               "행정규칙일련번호": hint["seq"], "발령번호": hint["noticeNo"],
                               "발령일자": hint["announceDate"], "시행일자": hint["effectiveDate"],
                               "제개정구분명": hint["revisionType"]})
    row.update(officialVersionHintVerified=True, catalogSeq=current.get("seq",""))
    print(f"[{std['code']}] 공식 상세 원문으로 검색 지연 버전 보완: {hint['seq']}", flush=True)
    return row


def diff_changed(prev: Optional[Dict[str, Any]], cur: Dict[str, Any]) -> Tuple[str, List[str]]:
    if cur["status"] != "FOUND":
        return "", []
    baseline = last_verified(prev)
    if not baseline:
        return "", []  # Initial verification is not evidence of a new publication.
    if cur.get("seq") != baseline.get("seq"):
        fields = [k for k in VERSION_FIELDS if (baseline.get(k) or "") != (cur.get(k) or "")]
        if older_version(baseline, cur):
            return "ROLLBACK", ["seq", *fields]
        hint = OFFICIAL_VERSION_HINTS.get(cur.get("code"))
        if (hint and not fields and cur.get("seq") == hint["seq"]
                and baseline.get("seq") in hint["aliases"] and matches_hint_version(cur, hint)):
            return "", []  # Same notice, confirmed alternate document identifier.
        if fields and cur.get("noticeNo") and cur.get("effectiveDate"):
            return "VERSION_CHANGE", ["seq", *fields]
        return "REVIEW", ["seq"]
    fields = [k for k in VERSION_FIELDS if (baseline.get(k) or "") != (cur.get(k) or "")]
    if fields:
        return "REVIEW", fields
    if baseline.get("sourceHash") and cur.get("sourceHash") != baseline["sourceHash"]:
        return "REVIEW", ["sourceHash"]
    return "", []


def batch_catalog(scope: str) -> List[Dict[str, Any]]:
    # One official list query per family. Every accepted record must still match its explicit code and exact title.
    payload = http_get_json(LAW_SEARCH_URL, {"OC":LAWGO_OC, "target":"admrul","type":"JSON",
                       "query":scope, "nw":"1","search":"1","display":"100","page":"1"})
    if not payload:
        return []
    items = extract_items(payload)
    root = payload.get("AdmRulSearch") or payload.get("admrulSearch") or {}
    try:
        total = int(root.get("totalCnt", -1))
    except (ValueError, TypeError):
        total = -1
    # Partial pages cannot establish the current list; individual searches recover missing records.
    if total < 0 or total != len(items) or total > 100:
        print(f"[{scope}] catalog incomplete: total={total}, rows={len(items)}",flush=True)
        return []
    return [item for item in items if len(title_identity(item)[1]) == 1
            and next(iter(title_identity(item)[1])).startswith(scope+"_")]


def discover_standards(scope: str, standards: List[Dict[str, Any]], items: List[Dict[str, Any]]) -> Tuple[List[Dict[str,Any]],List[Dict[str,Any]]]:
    known = {std["code"] for std in standards}
    added = []
    suffix = "화재안전성능기준" if scope == "NFPC" else "화재안전기술기준"
    for item in items:
        _, codes = title_identity(item)
        if len(codes) != 1:
            continue
        code = next(iter(codes))
        if not code.startswith(scope+"_") or code in known:
            continue
        org = str(item.get("소관부처명") or "")
        if org not in ({"소방청"} if scope == "NFPC" else {"소방청","국립소방연구원"}):
            continue
        title = STANDARD_CODE.sub("",identity_text(item.get("행정규칙명","")))
        title = re.sub(r"\(\s*\)|\[\s*\]", "", title).strip()
        if not title.endswith(suffix):
            continue
        candidate = {"code":code, "title":title,"orgName":org,"query":title}
        if match_standard(items,candidate)[0] != item:
            continue
        # Confirm independently by exact standard code, including official authority, identity and sequence.
        payload = http_get_json(LAW_SEARCH_URL,{"OC":LAWGO_OC,"target":"admrul","type":"JSON",
                   "query":code.replace("_"," "),"nw":"1","search":"1","display":"100"})
        verified, _ = match_standard(extract_items(payload or {}),candidate)
        if not verified or title_identity(verified)[1] != {code} or item_seq(verified) != item_seq(item) or verified.get("소관부처명") != org:
            print(f"[{scope}] Unconfirmed new-standard candidate {code}",flush=True)
            continue
        if not item.get("발령번호") or not item.get("시행일자"):
            continue
        known.add(code)
        added.append(candidate)
        print(f"[{scope}] Newly verified standard {code}",flush=True)
    return standards + added, added


def collect_scope(scope: str, standards: List[Dict[str, Any]], items: Optional[List[Dict[str,Any]]] = None, previous: Optional[Dict[str,Any]] = None) -> Dict[str, Any]:
    global CONSECUTIVE_ERRORS
    if items is None:
        CONSECUTIVE_ERRORS = 0
        items = batch_catalog(scope)
    results = {}
    for std in standards:
        item, _ = match_standard(items, std)
        if item is not None and title_identity(item)[1] == {std["code"]}:
            cur = build_snapshot(std,item)
            # A stale batch item merits one exact-name lookup, not acceptance as the latest.
            if not older_version(last_verified((previous or {}).get(std["code"])),cur):
                results[std["code"]] = cur
    if results:
        print(f"[{scope}] batch verified {len(results)}/{len(standards)}",flush=True)
    # Scheduled recovery after a partial check: today's verified standards already count toward
    # DAILY coverage. A manual dispatch is always fresh. Keep the actual per-record timestamp.
    if os.getenv("LAWGO_RESUME_DAY") == "1":
        for std in standards:
            code = std["code"]
            if code in results:
                continue
            baseline = last_verified((previous or {}).get(code))
            if not (previous or {}).get(code,{}).get("versionConflict") and baseline.get("seq") and str(baseline.get("checkedAt","")).startswith(TODAY):
                results[code] = {**baseline, "code":code,"title":std["title"],"status":"FOUND",
                                 "identityVerified":True,"error":"","reusedToday":True}

    for round_no in range(1, MAX_ROUNDS+1):
        missing = [std for std in standards if results.get(std["code"],{}).get("status") != "FOUND"]
        if not missing:
            break
        if round_no > 1 or CONSECUTIVE_ERRORS >= MAX_CONSECUTIVE_ERRORS:
            pause = max(60 if LAST_ERROR == "HTTP 429" else 0, min(180, RETRY_PAUSE * 2 ** min(round_no-1,3)))
            print(f"[{scope}] retry round {round_no}; {len(missing)} unresolved; pause {pause}s",flush=True)
            time.sleep(pause)
        CONSECUTIVE_ERRORS = 0
        for std in missing:
            key = std["code"]
            if CONSECUTIVE_ERRORS >= MAX_CONSECUTIVE_ERRORS:
                if key not in results:
                    results[key] = build_snapshot(std,None,error="연속 응답 실패로 이번 회차에서 보류",status="SKIPPED")
                continue
            cur = fetch_standard(std)
            results[key] = cur
            print(f"[{scope}] round {round_no} {key}: {cur['status']}",flush=True)
    return results


def process_scope(scope: str, standards_file: str, prev_scope: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
    standards = [s for s in load_json(standards_file, {"items": []}).get("items", []) if s.get("code")]
    global CONSECUTIVE_ERRORS
    CONSECUTIVE_ERRORS = 0
    catalog = batch_catalog(scope)
    standards, added = discover_standards(scope, standards, catalog)
    if added:
        save_json(standards_file, {"items":standards})
    latest: Dict[str, Any] = collect_scope(scope,standards,catalog,prev_scope)
    changes: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    stats = {"total": len(standards), "found": 0, "notFound": 0, "error": 0, "skipped": 0, "changed": 0, "review": 0, "reusedToday": 0}
    added_codes = {item["code"] for item in added}
    for std in standards:
        code = std["code"]
        prev = prev_scope.get(code)
        cur = recover_official_version(std,latest[code])
        latest[code] = cur
        stat_key = {"FOUND":"found", "NOT_FOUND":"notFound", "ERROR":"error", "SKIPPED":"skipped"}[cur["status"]]
        stats[stat_key] += 1
        if cur.get("reusedToday"):
            stats["reusedToday"] += 1
        kind, fields = diff_changed(prev, cur)
        record = {
            "scope": scope, "code": code, "title": std.get("title", ""), "status": cur["status"],
            "revisionType": cur.get("revisionType", ""), "announceDate": cur.get("announceDate", ""),
            "effectiveDate": cur.get("effectiveDate", ""), "noticeNo": cur.get("noticeNo", ""), "changedFields": fields, "url": cur.get("htmlUrl", "")
        }
        if code in added_codes:
            checks.append({**record,"kind":"NEW_STANDARD","reason":"공식 목록과 기준번호 재조회로 새 기준을 확인하여 감시목록에 추가했습니다."})
        if cur["status"] != "FOUND":
            prior = last_verified(prev)
            if prior:
                cur["lastVerified"] = prior
            checks.append({**record, "kind": "LOOKUP", "reason": cur["error"]})
        elif kind == "ROLLBACK":
            prior = last_verified(prev)
            reason = "앞서 감지한 버전보다 과거 시행·발령일의 문서가 재조회되었습니다. 최신본 확인 필요(개정 집계 제외)."
            cur.update(versionConflict=True,lastVerified=prior,error=reason)
            stats["review"] += 1
            checks.append({**record,"kind":"REVIEW","versionConflict":True,"seq":cur["seq"],
                           "previousSeq":prior["seq"],"previousUrl":official_url(prior["seq"]),"reason":reason})
        elif kind == "REVIEW":
            stats["review"] += 1
            checks.append({**record, "kind": kind, "reason": "검색 결과가 달라져 공식 원문 대조가 필요합니다. 개정으로 집계하지 않았습니다."})
        elif kind == "VERSION_CHANGE":
            stats["changed"] += 1
            prior = last_verified(prev)
            changes.append({**record, "kind": kind, "seq":cur["seq"], "previousSeq":prior["seq"],
                            "previousUrl":official_url(prior["seq"]), "previousEffectiveDate":prior.get("effectiveDate",""),
                            "previousAnnounceDate":prior.get("announceDate",""), "detailStatus":"PENDING", "reasonStatus":"PENDING"})
    return latest, changes, checks, stats

def reconcile_official_pending(pending: Dict[str, Any], latest: Dict[str, Any]) -> None:
    # Existing pending entry is the same publication; keep genuine previous edition
    # and first detection provenance when switching to its independently identified document.
    for code, hint in OFFICIAL_VERSION_HINTS.items():
        row = latest.get(code,{})
        if (row.get("status") != "FOUND" or row.get("seq") != hint["seq"]
                or not matches_hint_version(row,hint)):
            continue
        target = f"{code}:{hint['seq']}"
        for old_seq in hint["aliases"]:
            old_key = f"{code}:{old_seq}"
            old = pending.get(old_key)
            if not old or not matches_hint_version(old,hint) or old.get("kind") != "VERSION_CHANGE":
                continue
            if old.get("previousSeq") in (*hint["aliases"], hint["seq"], "", None):
                continue
            if target in pending and pending[target].get("previousSeq") != old.get("previousSeq"):
                continue  # Conflicting prior edition: do not silently overwrite.
            corrected = dict(old, seq=hint["seq"], priorCandidateSeq=old_seq, url=official_url(hint["seq"]),
                             reasonUrl=revision_reason_url(hint["seq"]), detailStatus="PENDING", reasonStatus="PENDING")
            for field in ("detail","detailCount","officialReason","reasonSource"):
                corrected.pop(field,None)
            pending[target] = corrected
            pending.pop(old_key)
            print(f"[{code}] 동일 공고의 상세 재조회 번호 보완: {old_seq} -> {hint['seq']}",flush=True)


def amendment_key(event: Dict[str, Any]) -> str:
    return f"{event.get('code','')}:{event.get('seq','')}"


def confirmed_amendment(event: Dict[str, Any]) -> bool:
    # A list hit or rollback is not an amendment. Exact official reason and body
    # identity must have been verified before a version may enter the alert ledger.
    return bool(event.get("kind") == "VERSION_CHANGE" and not event.get("versionConflict")
                and event.get("seq") and event.get("previousSeq") and event["seq"] != event["previousSeq"]
                and event.get("noticeNo") and event.get("effectiveDate")
                and "개정" in event.get("revisionType", "")
                and event.get("reasonStatus") == "CONFIRMED"
                and event.get("reasonSource") in ("OFFICIAL_API", "OFFICIAL_PAGE")
                and event.get("officialReason")
                and event.get("detailStatus") in ("COMPARED", "NO_TEXT_DIFF"))


def confirmed_events(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [e for e in record.get("changes", []) + record.get("detailUpdates", []) if confirmed_amendment(e)]


def daily_amendments(data: Dict[str, Any], events: List[Dict[str, Any]], day: str):
    """First official confirmation per code/version; same-day cumulative view, one alert per new confirmation."""
    dates = dict(data.get("confirmedAmendmentDates", {}))
    first_seen = {}
    previous_dates = set()
    daily = {}
    for record in reversed(data.get("records", [])):
        date = record.get("date", "")
        if date and date < day:
            previous_dates.add(date)
        for e in record.get("changes", []):
            if e.get("seq") and e.get("code"):
                first_seen.setdefault(amendment_key(e), date)
        for e in confirmed_events(record):
            key = amendment_key(e)
            date_first = dates.setdefault(key, date)
            if date == day and date_first == day:
                daily[key] = {**e, "detectedDate": first_seen.get(key) or first_seen.get(f"{e.get('code')}:{e.get('priorCandidateSeq')}") or date, "confirmedDate": day}
    outbox = dict(data.get("notificationOutbox", {}))
    newly = []
    for event in events:
        if not confirmed_amendment(event):
            continue
        key = amendment_key(event)
        current = {**event, "officialReason":deduplicate_reason(event["officialReason"]),
                   "detectedDate":first_seen.get(key) or first_seen.get(f"{event.get('code')}:{event.get('priorCandidateSeq')}") or day, "confirmedDate":day}
        if key not in dates:
            dates[key] = day
            newly.append(current)
            outbox[key] = current
        if dates[key] == day:
            daily[key] = current
    data["confirmedAmendmentDates"] = dates
    data["notificationOutbox"] = outbox
    # If yesterday was missed entirely, use the most recent actual observation instead.
    return list(daily.values()), newly, max(previous_dates, default="")


def post_webhook(record: Dict[str, Any], events: Optional[List[Dict[str, Any]]] = None) -> bool:
    events = [e for e in (events if events is not None else record.get("newAmendments", [])) if confirmed_amendment(e)]
    if not events:
        print("디스코드 알림 생략: 전일 대비 새로 확인된 개정 없음",flush=True)
        return True
    if not ALERT_WEBHOOK_URL:
        print("디스코드 알림 실패: 깃허브 Secret에 ALERT_WEBHOOK_URL 없음",flush=True)
        return False
    target_url = ALERT_WEBHOOK_URL[:-6] if ALERT_WEBHOOK_URL.endswith("/slack") else ALERT_WEBHOOK_URL
    # Each confirmed event contains the authoritative reason first, with a source link.
    embeds = []
    for c in events:
        reason = deduplicate_reason(c["officialReason"])
        if len(reason)>1024:
            reason=reason[:980]+"… (전체 내용은 공식 원문)"
        fields = [
            {"name":"개정 전 시행일 → 개정 시행일","value":(c.get("previousEffectiveDate") or "-")+" → "+c["effectiveDate"],"inline":False},
            {"name":"발령번호","value":c["noticeNo"],"inline":True},
            {"name":"최초 확인일","value":c.get("confirmedDate") or record["date"],"inline":True},
            {"name":"공식 제·개정이유 및 주요내용","value":reason,"inline":False}]
        embeds.append({"title":f"[개정 · {c['code'].replace('_',' ')}] {c['title']}"[:256],
                       "color":3447003,"fields":fields,"url":c.get("reasonUrl") or c.get("url")})
    # Keep each message well below Discord's 6000 total character limit.
    for offset in range(0,len(embeds),3):
        payload={"content":f"🔔 **[소방기준 개정]** 새로 확인된 개정 {len(events)}건 · {record['date']}",
                 "embeds":embeds[offset:offset+3]}
        req = urllib.request.Request(target_url, data=json.dumps(payload,ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type":"application/json; charset=utf-8","User-Agent":"Mozilla/5.0"},method="POST")
        try:
            with urllib.request.urlopen(req,timeout=12) as resp:
                resp.read()
        except Exception as exc:
            print(f"디스코드 알림 전송 실패: {type(exc).__name__}",flush=True)
            return False
        if offset+3<len(embeds):
            time.sleep(1)
    print("디스코드 알림 전송 성공!",flush=True)
    return True


def notify_saved(data: Dict[str, Any]) -> bool:
    records=data.get("records",[])
    if not records:
        return False
    outbox=data.get("notificationOutbox",{})
    # Successful batches are acknowledged individually so a failed later notice
    # does not resend acknowledged versions on the next successful run.
    events=list(outbox.items())
    if not events:
        return post_webhook(records[0],[])
    for key,event in events:
        if not post_webhook(records[0],[event]):
            return False
        outbox.pop(key,None)
        data["notificationOutbox"]=outbox
        save_json("data.json",data)
    return True


def main() -> None:
    global CONSECUTIVE_ERRORS
    if "--notify-only" in __import__("sys").argv:
        data = load_json("data.json",{})
        if not notify_saved(data):
            raise SystemExit("Discord notification failed")
        return
    if not LAWGO_OC:
        raise SystemExit("ENV LAWGO_OC is empty. Set GitHub Secret 'LAWGO_OC'.")
    data = load_json("data.json", {"lastRun": None, "records": []})
    snapshot = load_json("snapshot.json", {"nfpc": {}, "nftc": {}})

    nfpc_latest, nfpc_changes, nfpc_checks, nfpc_stats = process_scope("NFPC", "standards_nfpc.json", snapshot.get("nfpc", {}))
    nftc_latest, nftc_changes, nftc_checks, nftc_stats = process_scope("NFTC", "standards_nftc.json", snapshot.get("nftc", {}))

    all_changes = nfpc_changes + nftc_changes
    # Keep retryable detail work independently of the current version baseline.
    pending = dict(data.get("pendingDetails", {}))
    detail_updates = []
    new_events = {f"{c['code']}:{c['seq']}":c for c in all_changes}
    pending.update(new_events)
    reconcile_official_pending(pending,{**nfpc_latest,**nftc_latest})
    CONSECUTIVE_ERRORS = 0
    for key, change in list(pending.items()):
        before = (change.get("detailStatus"),change.get("reasonStatus"),change.get("officialReason"))
        # Fill the notice number from the matching source version; never from a different version.
        row = (nfpc_latest if change["scope"]=="NFPC" else nftc_latest).get(change["code"],{})
        candidate = row if row.get("seq")==change.get("seq") else last_verified(row)
        if candidate.get("seq")==change.get("seq") and candidate.get("noticeNo"):
            change["noticeNo"] = candidate["noticeNo"]
        result = enrich_change(change)
        after = (result.get("detailStatus"),result.get("reasonStatus"),result.get("officialReason"))
        if key in new_events:
            new_events[key].update(result)
        elif after != before and (result.get("officialReason") or result.get("detailStatus") != "PENDING"):
            detail_updates.append(dict(result))
        if result.get("detailStatus") != "PENDING" and result.get("reasonStatus") == "CONFIRMED":
            pending.pop(key,None)
    data["pendingDetails"] = pending
    
    checks = nfpc_checks + nftc_checks
    totals = {key: nfpc_stats[key] + nftc_stats[key] for key in nfpc_stats}
    incomplete = totals["total"] - totals["found"]
    new_standards = [entry for entry in checks if entry.get("kind") == "NEW_STANDARD"]
    daily, newly, comparison_date = daily_amendments(data, all_changes + detail_updates, TODAY)
    result = "개정" if daily else "신규 개정 미감지"
    # Operational check failures are independent of amendment labels and alerts.
    if incomplete:
        result += " · 일부 조회 미완료"
    comparison_note = f"비교 기준 {comparison_date}" if comparison_date else "비교 기준일 미확보"
    summary = (
        ("오늘 누적 " if totals["reusedToday"] else "") + f"조회 {totals['found']}/{totals['total']} · 미조회 {incomplete} "
        f"· 전일 대비 개정 {len(daily)}건 · 이번 조회 신규 확인 {len(newly)}건 · {comparison_note}"
        f" · 조회 보류 {totals['review']} · 상세 대기 {len(pending)}"
        + (f" · 앞선 오늘 조회 재사용 {totals['reusedToday']}개" if totals["reusedToday"] else "")
    )

    record = {
        "date": TODAY,
        "checkedAt": NOW().isoformat(timespec="seconds"),
        "scope": "NFPC/NFTC",
        "result": result,
        "summary": summary,
        "stats": {"nfpc": nfpc_stats, "nftc": nftc_stats},
        "changes": all_changes,
        "comparisonDate": comparison_date,
        "dailyAmendments": daily,
        "newAmendments": newly,
        "pendingDetailCodes": sorted({e.get("code","") for e in pending.values()}),
        "checks": checks,
        "detailUpdates": detail_updates,
        "newStandards": new_standards,
        "pendingDetailCount": len(pending),
        "reusedToday": totals["reusedToday"],
    }

    records = data.get("records", [])
    # Preserve each run, including same-day changes and failures.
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

    if os.getenv("LAWGO_DEFER_NOTIFICATION") != "1" and not notify_saved(data):
        raise SystemExit("Discord notification failed")

if __name__ == "__main__":
    main()

