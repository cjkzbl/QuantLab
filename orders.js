"use strict";

// Amounts are in the same currency. Round once, allocating the remaining cents to BIL.
function planOrders(event, percent, tqqq, bil, cash) {
  const balances = [tqqq, bil, cash];
  if (!balances.every(x => Number.isFinite(x) && x >= 0 && x < 1e11) ||
      !["monthly", "exit", "hold"].includes(event) ||
      !Number.isInteger(percent) || percent < 0 || percent > 90 ||
      (event === "exit" && percent !== 0)) {
    throw new Error("请核对持仓和信号");
  }
  if (event === "hold" && percent > 0) return [];
  const [t, b, c] = balances.map(x => Math.round(x * 100));
  const total = t + b + c;
  const goal = Math.round(total * percent / 100);
  return [["TQQQ", (goal - t) / 100], ["BIL", (total - goal - b) / 100]]
    .filter(([, amount]) => amount !== 0)
    .sort((a, b) => Math.sign(a[1]) - Math.sign(b[1]));
}

if (typeof module !== "undefined") module.exports = planOrders;

if (typeof document !== "undefined") {
  const box = document.querySelector("[data-orders]");
  const { event, percent, expiry } = box.dataset;
  const inputs = [...box.querySelectorAll("input")];
  const result = box.querySelector("output");
  const button = box.querySelector("button");
  const format = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  function checkDate() {
    const changed = location.hash.startsWith("#orders-") && location.hash !== "#" + box.id;
    const expired = !(Date.now() < Date.parse(expiry));
    button.disabled = changed || expired;
    if (changed) {
      result.textContent = "邮件与看板日期不同，已暂停计算。请核对最新邮件，不要照旧单操作。";
      box.scrollIntoView();
    } else {
      result.textContent = expired ? "本次交易时段已过，请等最新信号。" : "";
    }
    return !button.disabled;
  }
  window.addEventListener("hashchange", checkDate);
  checkDate();
  for (const input of inputs) input.addEventListener("input", checkDate);
  button.addEventListener("click", () => {
    if (!checkDate()) return;
    for (const field of inputs) if (!field.reportValidity()) return;
    const orders = planOrders(event, Number(percent), ...inputs.map(field => field.valueAsNumber));
    result.textContent = orders.length ? orders.map(([symbol, value], i) =>
      (i + 1) + ". " + (value < 0 ? "卖出 " : "买入 ") + symbol + " 约 " + format.format(Math.abs(value)) + " 美元"
    ).join("\n") : "无需下单。";
  });
}
