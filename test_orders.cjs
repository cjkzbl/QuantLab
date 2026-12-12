const test = require("node:test");
const assert = require("node:assert/strict");
const plan = require("./orders.js");
const base = {event:"monthly", percent:60, tShares:"0", bShares:"0", tPrice:"50", bPrice:"100",
              cash:"1000", reserve:"0", tDigits:"3", bDigits:"3"};
function run(data) {return plan({...base,...data});}
function legs(data) {return run(data).orders.map(o => [o.asset,o.side,o.shares]);}

test("order quantities use portfolio targets, not the deposit alone, and sales come first", () => {
  assert.deepEqual(legs({tShares:"140",bShares:"20"}), [["TQQQ","sell","20"],["BIL","buy","20"]]);
  assert.deepEqual(legs({tShares:"40",bShares:"70"}), [["BIL","sell","30"],["TQQQ","buy","80"]]);
  assert.deepEqual(legs({}), [["TQQQ","buy","12"],["BIL","buy","4"]]);
});
test("fractions round down separately, use cash once and honor reserve", () => {
  const data={tPrice:"45.92", bPrice:"91.51", tDigits:"4", bDigits:"0",reserve:"2"};
  const result=run(data);
  assert.deepEqual(legs(data),[["TQQQ","buy","13.04"],["BIL","buy","4"]]);
  assert.ok(result.remaining >= 2);
  assert.deepEqual(legs({cash:"10.15",tPrice:"3",bPrice:"2",tDigits:"2"}),[["TQQQ","buy","2.03"],["BIL","buy","2.03"]]);
});
test("exit sells exactly what is held, including nonstandard fractional residue", () => {
  assert.deepEqual(legs({event:"exit",percent:0,tShares:"2.12345",cash:"0",tDigits:"0"}),
    [["TQQQ","sell","2.12345"],["BIL","buy","1.061"]]);
  assert.deepEqual(legs({event:"hold",percent:0,tShares:"2",cash:"0"}),[["TQQQ","sell","2"],["BIL","buy","1"]]);
  assert.deepEqual(legs({event:"hold",percent:0,bShares:"20",cash:"0"}),[]);
  assert.deepEqual(legs({event:"hold",tShares:"10",bShares:"2"}),[]);
});
test("a rounded sale or skipped tiny trade cannot finance excess purchases", () => {
  assert.deepEqual(legs({tShares:"2.5",cash:"0",tDigits:"0",percent:70}),[]);
  assert.deepEqual(legs({cash:"1.50"}),[]);
  assert.ok(run({cash:"1.50"}).notes.length > 0);
  assert.deepEqual(legs({cash:"100",reserve:"2",percent:0,bPrice:"100",bDigits:"4"}),[["BIL","buy","0.98"]]);
});
test("reject zero prices, invalid holdings, inconsistent exits and bad steps", () => {
  for (const field of [{tPrice:"0"},{bPrice:""},{tShares:"-1"},{bShares:null},{cash:"NaN"},{reserve:"-1"},
    {tDigits:"7"},{bDigits:"-1"},{percent:100},{event:"exit"},{event:"x"}]) assert.throws(()=>run(field));
});
