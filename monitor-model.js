(function (root) {
  "use strict";
  const STATUS = Object.freeze({
    FOUND: ["ok", "조회 확인"],
    REVIEW: ["neutral", "조회 보류"],
    AMENDED: ["change", "개정"],
    NOT_FOUND: ["warn", "일치 문서 미조회"],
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
  function deduplicateReason(reason) {
    const lines = String(reason || "").split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
    for (let width=1; width<=Math.floor(lines.length/2); width++) {
      if (lines.length % width===0 && lines.every((line,i)=>line===lines[i%width])) return lines.slice(0,width).join("\n");
    }
    return lines.join("\n");
  }
  function detailPreviewNotice(event) {
    if (event.detailStatus==="PENDING") return "상세 조문 조회 대기";
    if (!event.detail?.length) return "";
    const count=event.detailCount>event.detail.length ? "전체 변경 구간 "+event.detailCount+"개 중 "+event.detail.length+"개 표시. " : "";
    return count+"일부 조문 변경 구간 미리보기입니다. 변경 조문 전체 목록이 아니며, 공식 원문에서 전체 내용을 확인하세요.";
  }
  function reasonUrl(seq) {
    return /^\d{10,20}$/.test(String(seq || "")) ? "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq="+seq+"&chrClsCd=&urlMode=admRulRvsInfoR" : "";
  }
  const eventKey=e=>String(e.code||"")+":"+String(e.seq||"");
  function confirmedAmendment(e) {
    return !!(e.kind==="VERSION_CHANGE" && !e.versionConflict && e.seq && e.previousSeq && e.seq!==e.previousSeq &&
      e.noticeNo && e.effectiveDate && String(e.revisionType||"").includes("개정") &&
      e.reasonStatus==="CONFIRMED" && ["OFFICIAL_API","OFFICIAL_PAGE"].includes(e.reasonSource) &&
      e.officialReason && ["COMPARED","NO_TEXT_DIFF"].includes(e.detailStatus));
  }
  function recordAmendments(record) {
    return (record?.dailyAmendments || [...(record?.changes||[]),...(record?.detailUpdates||[])]).filter(confirmedAmendment);
  }
  function decorateRecords(records) {
    // Migrate the presentation of old logs without modifying historical evidence.
    // For each date retain only first-confirmed versions up to that run, not yesterday's events.
    const dates=new Map(), days=new Map(), output=[];
    let mostRecentDay="";
    for(const record of [...records].reverse()) {
      const day=record.date||"";
      const today=days.get(day)||new Map();
      const events=[...(record.changes||[]),...(record.detailUpdates||[]),...(record.dailyAmendments||[])].filter(confirmedAmendment);
      for(const e of events) {
        const key=eventKey(e);
        if(!dates.has(key))dates.set(key,e.confirmedDate||day);
        if(dates.get(key)===day)today.set(key,e);
      }
      days.set(day,today);
      const priorDate=day!==mostRecentDay?mostRecentDay:output.at(-1)?.comparisonDate||"";
      output.push({...record,comparisonDate:record.comparisonDate??priorDate,dailyAmendments:[...today.values()]});
      if(day)mostRecentDay=day;
    }
    return output.reverse();
  }
  function build(nfpc, nftc, snapshot, record) {
    const table = {...snapshot?.nfpc, ...snapshot?.nftc};
    const repeated = new Map();
    for (const row of Object.values(table)) {
      if (row?.status === "FOUND" && row.seq) repeated.set(String(row.seq), (repeated.get(String(row.seq)) || 0) + 1);
    }
    const amended = new Map(recordAmendments(record).map(e=>[e.code,e]));
    const reviews = new Map((record?.checks || []).filter(x => x.kind === "REVIEW").map(x => [x.code,x]));
    return [["nfpc", nfpc], ["nftc", nftc]].flatMap(([family, standards]) =>
      standards.map(def => {
        const row = table[def.code] || {};
        const duplicate = row.status === "FOUND" && (repeated.get(String(row.seq)) || 0) > 1;
        const verified = row.status === "FOUND" && row.identityVerified === true && !!official(row.htmlUrl, row.seq) && !duplicate;
        const status = duplicate ? "NOT_FOUND" : verified ? (reviews.has(def.code) || row.versionConflict ? "REVIEW" : amended.get(def.code)?.seq===row.seq ? "AMENDED" : "FOUND") :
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
      (status === "all" || (status === "attention" ? !(["FOUND","AMENDED"].includes(row.status)) : status === "FOUND" ? row.verified : row.status === status)) &&
      (!q || [row.code,row.title,row.query].some(term => keyText(term).includes(q))));
  }
  function recordInfo(record) {
    const current = Array.isArray(record?.checks);
    const totals = Object.values(record?.stats || {});
    const missed = totals.reduce((n,s) => n + (s.error || 0) + (s.notFound || 0) + (s.skipped || 0),0);
    const changes = current ? recordAmendments(record).length : null;
    const reviewCodes=current ? record.checks.filter(e=>e.kind==="REVIEW").map(e=>e.code) : [];
    const reviews = Array.isArray(record?.pendingDetailCodes) ? new Set([...reviewCodes,...record.pendingDetailCodes]).size : reviewCodes.length+(record?.pendingDetailCount||0);
    const label = changes > 0 ? ["change","개정"] : current ? (missed ? ["neutral","조회 미완료"] : ["ok","신규 개정 미감지"]) : ["neutral","이전 방식"];
    return {current, missed, changes, reviews, label};
  }
  function overview(rows, latest, lastRun, now = Date.now()) {
    const found = rows.filter(x=>x.verified).length;
    const attention = rows.filter(x=>!["FOUND","AMENDED"].includes(x.status)).length;
    const info = recordInfo(latest);
    const ts = Date.parse(lastRun || latest?.checkedAt || "");
    const stale = !Number.isFinite(ts) || now - ts > 36 * 3600000;
    const percent = rows.length ? Math.floor(100 * found / rows.length) : null;
    const lead = !latest ? "점검 이력을 불러오지 못했습니다." : info.current ?
      (info.changes>0 ? "전일 대비 신규 개정 "+info.changes+"건" : "전일 대비 신규 개정 미감지")+
      (latest.comparisonDate ? " · 비교 기준 "+latest.comparisonDate : "")+
      (attention || latest.pendingDetailCount ? " · 별도 조회 보류는 개정 집계에서 제외됩니다." : "") :
      "최근 점검은 이전 방식으로 기록됐습니다.";
    return {found, attention, percent, label:(stale && latest ? "점검 기록이 36시간 이상 갱신되지 않았습니다. " : "")+lead,
      warning:!latest || stale || info.missed > 0, changes:info.changes};
  }
  root.FireModel = {STATUS, official, reasonUrl, deduplicateReason, detailPreviewNotice, eventKey, confirmedAmendment, recordAmendments, decorateRecords, build, filter, codeText, dateText, recordInfo, overview};
  if (typeof module !== "undefined") module.exports = root.FireModel;
})(globalThis);

