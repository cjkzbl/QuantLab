const test = require("node:test");
const assert = require("node:assert/strict");
const orders = require("./orders.js");
test("use whole portfolio including the one cash deposit, selling first", () => {
  assert.deepEqual(orders("monthly", 60, 7000, 2000, 1000), [["TQQQ", -1000], ["BIL", 2000]]);
  assert.deepEqual(orders("monthly", 60, 2000, 7000, 1000), [["BIL", -3000], ["TQQQ", 4000]]);
  assert.deepEqual(orders("monthly", 60, 0, 0, 1000), [["TQQQ", 600], ["BIL", 400]]);
});
test("hold does not rebalance drift, exit also covers old holdings, never duplicate a sale", () => {
  assert.deepEqual(orders("hold", 60, 750, 250, 0), []);
  assert.deepEqual(orders("exit", 0, 750, 250, 0), [["TQQQ", -750], ["BIL", 750]]);
  assert.deepEqual(orders("hold", 0, 50, 950, 0), [["TQQQ", -50], ["BIL", 50]]);
  assert.deepEqual(orders("hold", 0, 0, 1000, 0), []);
  assert.deepEqual(orders("monthly", 0, 0, 1000, 100), [["BIL", 100]]);
});
test("cents, invalid input and missing data", () => {
  assert.deepEqual(orders("monthly", 60, 0, 0, 1.01), [["TQQQ", .61], ["BIL", .40]]);
  for (const bad of [-1, Number.NaN, Infinity, null, ""]) {
    assert.throws(() => orders("monthly", 60, 0, bad, 0));
  }
});
