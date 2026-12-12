const test = require("node:test");
const assert = require("node:assert/strict");
const plan = require("./orders.js");
const base = {event:"monthly", asset:"TQQQ", cash:"1000", price:"50", reserve:"0", digits:"3"};
function run(data) { return plan({...base,...data}); }
function legs(data) { return run(data).orders.map(o => [o.asset,o.side,o.shares]); }

test("one buy using actual cash once, no estimated proceeds", () => {
  assert.deepEqual(legs({}), [["TQQQ","buy","20"]]);
  assert.deepEqual(legs({event:"exit",asset:"BIL",cash:"460",reserve:"2",price:"91.51"}), [["BIL","buy","5.004"]]);
  assert.deepEqual(legs({event:"exit",asset:"BIL",cash:"0"}), []);
});
test("round down to broker step after reserving costs", () => {
  const data = {cash:"1000",price:"45.92",reserve:"2"};
  assert.deepEqual(legs(data), [["TQQQ","buy","21.733"]]);
  assert.ok(run(data).remaining >= 2);
  assert.deepEqual(legs({...data, digits:"0"}), [["TQQQ","buy","21"]]);
  assert.deepEqual(legs({cash:"10.15",price:"5",digits:"2"}), [["TQQQ","buy","2.03"]]);
  assert.deepEqual(legs({cash:"0.99"}), []);
  assert.deepEqual(legs({cash:"43",digits:"0"}), []);
});
test("hold cannot suggest a new order without explicit catch-up", () => {
  for (const asset of ["TQQQ","BIL"]) {
    assert.deepEqual(legs({event:"hold",asset}), []);
    assert.deepEqual(legs({event:"hold",asset,catchUp:true}), [[asset,"buy","20"]]);
  }
});
test("invalid plans, prices and balances are rejected", () => {
  for (const data of [{asset:"QQQ"},{price:"0"},{price:""},{cash:"NaN"},{reserve:"-1"},{reserve:"1100"},
    {digits:"7"},{digits:"-1"},{event:"exit"},{event:"x"},{percent:90}]) assert.throws(()=>run(data));
});
