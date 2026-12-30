(function (root) {
  "use strict";
  const STATUS = Object.freeze({
    FOUND: ["ok", "조회 확인"],
    REVIEW: ["warn", "원문 대조"],
    NOT_FOUND: ["warn", "확인 필요"],
    ERROR: ["error", "조회 오류"],
    SKIPPED: ["neutral", "미조회"],
  });
  const OFFICIAL_BASE = "https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=";
  const REFERENCE = {NFTC_103: OFFICIAL_BASE + "2100000281674"};
  const OFFICIAL_PATH = "/LSW/admRulInfoP.do";
  const formatter = new Intl.DateTimeFormat("ko-KR", {timeZone:"Asia/Seoul", year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
  const keyText = value => String(value ?? "").normalize("NFKC").toLowerCase().replace(/[\s_-]/g, "");
  const codeText = value => String(value ?? "").replace("_", " ");
  const dateText = value => {
    const dt = new Date(value || NaN);
    return Number.isFinite(dt.valueOf()) ? formatter.format(dt) + " KST" : "—";
  };
  function official(value, seq) {
    try {
      const u = new URL(value);
      const id = u.searchParams.get("admRulSeq");
      if (u.origin === "https://www.law.go.kr" && u.pathname === OFFICIAL_PATH && !u.username && !u.password &&
          /^\d{10,20}$/.test(id || "") && (!seq || String(seq) === id)) return OFFICIAL_BASE + id;
    } catch { /* missing or invalid URL */ }
    return /^\d{10,20}$/.test(String(seq || "")) ? OFFICIAL_BASE + seq : "";
  }
  function reasonUrl(seq) {
    return /^\d{10,20}$/.test(String(seq || "")) ? "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq="+seq+"&chrClsCd=&urlMode=admRulRvsInfoR" : "";
  }
  function build(nfpc, nftc, snapshot, record) {
    const table = {...snapshot?.nfpc, ...snapshot?.nftc};
    const repeated = new Map();
    for (const row of Object.values(table)) {
      if (row?.status === "FOUND" && row.seq) repeated.set(String(row.seq), (repeated.get(String(row.seq)) || 0) + 1);
    }
    const reviews = new Map((record?.checks || []).filter(x => x.kind === "REVIEW").map(x => [x.code,x]));
    return [["nfpc", nfpc], ["nftc", nftc]].flatMap(([family, standards]) =>
      standards.map(def => {
        const row = table[def.code] || {};
        const duplicate = row.status === "FOUND" && (repeated.get(String(row.seq)) || 0) > 1;
        const verified = row.status === "FOUND" && row.identityVerified === true && !!official(row.htmlUrl, row.seq) && !duplicate;
        const status = duplicate ? "NOT_FOUND" : verified ? (reviews.has(def.code) || row.versionConflict ? "REVIEW" : "FOUND") :
          row.status === "ERROR" || row.status === "SKIPPED" ? row.status : "NOT_FOUND";
        const reference = REFERENCE[def.code] || "";
        const source = verified && !row.versionConflict ? official(row.htmlUrl, row.seq) : "";
        const prior = row.lastVerified && official(row.lastVerified.htmlUrl, row.lastVerified.seq) ? row.lastVerified : null;
        const reason = duplicate ? "서로 다른 기준 번호가 같은 문서에 연결되어 해당 조회 결과를 사용하지 않습니다." :
          row.error || reviews.get(def.code)?.reason || (!verified && row.status === "FOUND" ? "기준 번호 재검증이 필요합니다." : "");
        return {family, code:def.code, title:def.title, query:def.query, status, verified, source, prior, reference,
          checkedAt:row.checkedAt, reason, effectiveDate:verified && !row.versionConflict ? row.effectiveDate : "",
          announceDate:verified && !row.versionConflict ? row.announceDate : "", noticeNo:verified && !row.versionConflict ? row.noticeNo : "", revisionType:verified && !row.versionConflict ? row.revisionType : ""};
      }));
  }
  function filter(rows, family, status, query) {
    const q = keyText(query);
    return rows.filter(row => (family === "all" || row.family === family) &&
      (status === "all" || (status === "attention" ? row.status !== "FOUND" : status === "FOUND" ? row.verified : row.status === status)) &&
      (!q || [row.code,row.title,row.query].some(term => keyText(term).includes(q))));
  }
  function recordInfo(record) {
    const current = Array.isArray(record?.checks);
    const totals = Object.values(record?.stats || {});
    const missed = totals.reduce((n,s) => n + (s.error || 0) + (s.notFound || 0) + (s.skipped || 0),0);
    const changes = current ? (record.changes || []).filter(e=>e.kind === "VERSION_CHANGE").length : null;
    const reviews = current ? record.checks.filter(e=>e.kind === "REVIEW").length + (record.pendingDetailCount || 0) : 0;
    const label = missed || reviews ? ["warn", "확인 필요"] : record?.newStandards?.length ? ["change","신규 기준"] : changes > 0 ? ["change", "신규 버전 감지"] :
      current ? ["ok", "변경 미감지"] : ["neutral", "이전 방식"];
    return {current, missed, changes, reviews, label};
  }
  function overview(rows, latest, lastRun, now = Date.now()) {
    const found = rows.filter(x=>x.verified).length;
    const attention = rows.filter(x=>x.status !== "FOUND").length;
    const info = recordInfo(latest);
    const ts = Date.parse(lastRun || latest?.checkedAt || "");
    const stale = !Number.isFinite(ts) || now - ts > 36 * 3600000;
    const percent = rows.length ? Math.floor(100 * found / rows.length) : null;
    const lead = !latest ? "점검 이력을 확인할 수 없습니다." : latest.pendingDetailCount > 0 ? "개정 전·후 조문 대조 대기 "+latest.pendingDetailCount+"건이 있습니다." : latest.newStandards?.length ? "신규 기준 "+latest.newStandards.length+"개를 감시목록에 등록했습니다." : attention ?
      "최근 점검에서 확인이 필요한 기준 " + attention + "건이 있습니다." : info.changes > 0 ?
      "신규 버전 " + info.changes + "건이 감지됐습니다. 원문에서 개정 내용을 확인하세요." : info.current ?
      "확인된 기준에서 공식 문서 버전 변경이 감지되지 않았습니다." : "최근 점검은 이전 방식으로 기록됐습니다.";
    return {found, attention, percent, label:(stale && latest ? "점검 기록이 36시간 이상 갱신되지 않았습니다. " : "")+lead,
      warning:!latest || stale || attention > 0 || info.missed > 0 || info.reviews > 0, changes:info.changes};
  }
  root.FireModel = {STATUS, official, reasonUrl, build, filter, codeText, dateText, recordInfo, overview};
  if (typeof module !== "undefined") module.exports = root.FireModel;
})(globalThis);

