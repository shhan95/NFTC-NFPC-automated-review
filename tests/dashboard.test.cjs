const {readFileSync} = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const {test} = require("node:test");
function load() {
  const els = {};
  const elm = id => els[id] ??= {textContent:"", innerHTML:"", value:id === "statusFilter" ? "all" : "",
     addEventListener(){}, showModal(){this.opened = true}};
  const sandbox = {URL, document:{getElementById:elm, querySelectorAll:() => []},
    fetch: async path => ({json: async () => JSON.parse(readFileSync(path,"utf8"))})};
  vm.createContext(sandbox);
  const ready = vm.runInContext(readFileSync("app.js","utf8"),sandbox);
  return {elm, ready, run:js=>vm.runInContext(js,sandbox)};
}
test("legacy duplicate shows warning and correct direct reference",async () => {
  const {elm,ready,run} = load();
  await ready;
  run('SNAP.nftc.NFTC_103={status:"FOUND",seq:"2100000250560"}; SNAP.nftc.NFTC_103A={status:"FOUND",seq:"2100000250560"}; TAB="nftc"; renderStats(); renderStandards(); openDetail("NFTC_103")');
  assert.match(elm("latestResult").textContent,/미확인/);
  assert.match(elm("dlgBody").innerHTML,/확인 필요/);
  assert.doesNotMatch(elm("dlgBody").innerHTML,/2100000250560/);
  assert.match(elm("dlgBody").innerHTML,/2100000275054/);
});
test("failed lookup displays last confirmed document as historical only",async () => {
  const {elm,ready,run} = load();
  await ready;
  run('TAB="nftc"; SNAP.nftc.NFTC_103={status:"ERROR",error:"일시 오류",lastVerified:{htmlUrl:NFTC_103_REFERENCE,checkedAt:"test day"}}; openDetail("NFTC_103")');
  assert.match(elm("dlgBody").innerHTML,/조회 오류/);
  assert.match(elm("dlgBody").innerHTML,/현행 재확인 필요/);
  assert.match(elm("dlgBody").innerHTML,/test day/);
});
test("incomplete runs and hash-only differences are not green or counted as changes",async () => {
  const {elm,ready,run} = load();
  await ready;
  run('LOG={records:[{date:"date",result:"일부 조회 미확인 · 원문 대조 필요",changes:[],checks:[{scope:"NFTC",code:"NFTC_103",kind:"REVIEW",reason:"hash"}]}]}; renderLogs(); renderStats(); openLogDetail(LOG.records[0])');
  assert.match(elm("logList").innerHTML,/badge warn/);
  assert.equal(elm("changeCount").textContent,"0");
  assert.match(elm("dlgBody").innerHTML,/원문 대조 필요/);
});
