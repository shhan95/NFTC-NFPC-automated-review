const {readFileSync} = require("node:fs");
const assert = require("node:assert/strict");
const {test} = require("node:test");
const M = require("../monitor-model.js");
const read=file=>JSON.parse(readFileSync(file,"utf8"));
const data=read("data.json"), rows=M.build(read("standards_nfpc.json").items,read("standards_nftc.json").items,read("snapshot.json"),data.records[0]);
const defs=[{code:"NFTC_103",title:"스프링클러설비"},{code:"NFTC_103A",title:"간이스프링클러설비"}];
const found={status:"FOUND",identityVerified:true,seq:"2100000281674",effectiveDate:"2026.07.01"};
test("existing dataset retains all watchlist items; queries accept spaces and separators",()=>{
  assert.equal(rows.length,82);
  assert.equal(M.filter(rows,"nftc","all","NFTC 103A").length,1);
  assert.equal(M.filter(rows,"all","all","nftc_103a").length,1);
  assert.equal(M.filter(rows,"nfpc","all","NFTC 103A").length,0);
});
test("duplicate official version never gets a verified status",()=>{
  const xs=M.build([],defs,{nftc:{NFTC_103:found,NFTC_103A:found}},{checks:[]});
  assert.deepEqual(xs.map(x=>x.status),["NOT_FOUND","NOT_FOUND"]);
  assert.equal(xs[0].source,"");
  assert.match(xs[0].reference,/2100000281674/);
});
test("failed result never presents a saved source as current",()=>{
  const [x]=M.build([],defs,{nftc:{NFTC_103:{status:"ERROR",lastVerified:found}}},null);
  assert.equal(x.status,"ERROR");assert.ok(x.prior);assert.equal(x.source,"");
});
test("source links reject other hosts, credentials and non-permalink paths",()=>{
  assert.equal(M.official("https://example.org/LSW/admRulInfoP.do?admRulSeq=2100000281674"),"");
  assert.equal(M.official("https://abc@www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=2100000281674"),"");
  assert.equal(M.official("https://www.law.go.kr/wrong?admRulSeq=2100000281674"),"");
  assert.match(M.official(undefined,found.seq),/^https:\/\/www\.law\.go\.kr\//);
});
test("review requires attention but does not count as an official version change",()=>{
  const run={checks:[{kind:"REVIEW",code:"NFTC_103"}],changes:[],stats:{nftc:{found:1}}};
  const xs=M.build([],[defs[0]],{nftc:{NFTC_103:found}},run);
  const result=M.overview(xs,run,"2026-12-13T00:30:00+09:00",Date.parse("2026-12-13T01:00:00+09:00"));
  assert.equal(result.attention,1);assert.equal(result.changes,0);assert.equal(result.percent,100);
  assert.equal(M.filter(xs,"all","FOUND","").length,1);
  assert.equal(M.filter(xs,"all","attention","").length,1);
});
test("outdated or legacy runs are not presented as fresh verified changes",()=>{
  const legacy={result:"변경 있음",changes:[{sourceHash:"x"}],stats:{nftc:{error:1}}};
  assert.equal(M.recordInfo(legacy).changes,null);
  assert.equal(M.recordInfo(legacy).missed,1);
  const r=M.overview(rows,data.records[0],"2026-12-01",Date.parse("2026-12-13"));
  assert.ok(r.warning);assert.match(r.label,/36시간/);
});


test("rollback hides stale date as current and reason link is safe",()=>{
  const [x]=M.build([], [defs[0]], {nftc:{NFTC_103:{...found,versionConflict:true,lastVerified:{...found,seq:"2100000290482"}}}}, {checks:[{kind:"REVIEW",code:"NFTC_103"}]});
  assert.equal(x.status,"REVIEW");assert.equal(x.effectiveDate,"");assert.equal(x.source,"");assert.ok(x.prior);
  assert.equal(M.reasonUrl("garbage"),"");assert.match(M.reasonUrl("2100000290710"),/urlMode=admRulRvsInfoR/);
});

test("run 361 official reasons display only one identical full block and previews remain qualified",()=>{
  const fixture=read("tests/run361.json");
  assert.equal(fixture.record.detailUpdates.length,3);
  for (const entry of fixture.record.detailUpdates) {
    assert.equal(entry.reasonStatus,"CONFIRMED");
    const reason=M.deduplicateReason(entry.officialReason);
    assert.equal(reason.split("◇ 제ㆍ개정 이유").length,2);
    assert.equal(reason.split("◇ 주요내용").length,2);
    assert.equal(entry.officialReason,reason+"\n"+reason);
    assert.match(M.detailPreviewNotice(entry),/변경 조문 전체 목록이 아니며/);
  }
  const entry=fixture.record.detailUpdates.find(x=>x.code==="NFTC_607");
  assert.match(M.deduplicateReason(entry.officialReason),/1\.7\.1\.6/);
  assert.match(M.detailPreviewNotice(entry),/미리보기/);
  assert.equal(M.deduplicateReason("a\nb\na\nc"),"a\nb\na\nc");
  assert.equal(M.recordInfo(fixture.record).changes,3);
  assert.equal(M.recordInfo(fixture.record).label[1],"개정");
  assert.equal(Object.keys(fixture.pendingDetails).length,1);
});


test("daily history labels only newly confirmed amendments and retains same-day cumulative comparison",()=>{
  const f=read("tests/run361.json"), d=f.record.date;
  const records=M.decorateRecords([
    {date:"2026-12-31",checks:[],changes:[],detailUpdates:f.record.detailUpdates},
    {date:d,checks:[],changes:[]},f.record,{date:"2026-12-29",checks:[],changes:[]}
  ]);
  assert.equal(M.recordInfo(records[0]).changes,0);
  assert.equal(M.recordInfo(records[1]).changes,3);
  assert.equal(M.recordInfo(records[2]).label[1],"개정");
  assert.equal(records[2].comparisonDate,"2026-12-29");
  assert.equal(M.recordInfo(records[0]).label[1],"신규 개정 미감지");
  const candidate=Object.values(f.pendingDetails)[0];
  assert.equal(M.confirmedAmendment(candidate),false);
  assert.equal(M.confirmedAmendment(f.record.checks[0]),false);
  const entry=f.record.detailUpdates[0];
  const [amended]=M.build([{code:entry.code,title:entry.title}],[],{nfpc:{[entry.code]:{...found,seq:entry.seq}}},records[2]);
  assert.equal(amended.status,"AMENDED");
  assert.equal(M.filter([amended],"all","attention","").length,0);
  assert.equal(M.filter([amended],"all","AMENDED","").length,1);
});
