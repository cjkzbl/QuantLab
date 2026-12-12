"use strict";

// Quantities use 8 decimal places, prices 6. Keep exact products until display.
const SHARE = 100000000n;
const USD = SHARE * 1000000n;
function units(value, places) {
  const raw = String(value).trim();
  if (!/^(?:\d{1,12}(?:\.\d*)?|\.\d+)$/.test(raw)) throw Error("请输入有效的非负数字。");
  const [integer, fraction = ""] = raw.split(".");
  if (fraction.length > places) throw Error("小数位过多，请核对持仓或报价。");
  return BigInt(integer + fraction.padEnd(places, "0"));
}
function shareText(n) {
  const s = String(n).padStart(9, "0");
  return (s.slice(0, -8) + "." + s.slice(-8)).replace(/\.?0+$/, "");
}
function dollars(value) { return Number(value) / Number(USD); }
function planOrders(data) {
  const {event, asset} = data;
  if (!["TQQQ","BIL"].includes(asset) || "percent" in data ||
      !["hold","monthly","exit"].includes(event) || (event === "exit" && asset !== "BIL")) {
    throw Error("目标无效，请刷新页面。");
  }
  const cash = units(data.cash, 2) * (USD / 100n);
  const reserve = units(data.reserve, 2) * (USD / 100n);
  if (reserve > cash) throw Error("预留金额不能超过可用现金。");
  const digits = String(data.digits);
  const price = units(data.price, 6);
  if (!/^[0-6]$/.test(digits) || price === 0n) throw Error("请填写正数报价，并核对可交易精度。");
  const skip = note => ({orders:[], notes:[note], remaining:dollars(cash)});
  if (event === "hold" && data.catchUp !== true) return skip("持有 " + asset + " 即可，无需下单。");
  // Only available cash enters the calculation. Unfilled sells never finance purchases.
  const step = 10n ** (8n - BigInt(digits));
  const qty = (cash - reserve) / price / step * step;
  const amount = qty * price;
  if (amount < USD) return skip("可买金额不足 1 美元或最小股数，已跳过。");
  return {orders:[{asset, side:"buy", shares:shareText(qty), amount:dollars(amount)}],
          notes:[], remaining:dollars(cash - amount)};
}

if (typeof module !== "undefined") module.exports = planOrders;
if (typeof document !== "undefined") {
  const box = document.querySelector("[data-orders]");
  const {event, asset, expiry} = box.dataset;
  const result = box.querySelector("output");
  const button = box.querySelector("button");
  const catchUp = box.querySelector('[name="catchUp"]');
  const fields = box.querySelector(".order-fields");
  const money = new Intl.NumberFormat("zh-CN", {style:"currency", currency:"USD"});
  function checkDate() {
    const changed = location.hash.startsWith("#orders-") && location.hash !== "#" + box.id;
    const expired = !(Date.now() < Date.parse(expiry));
    fields.hidden = event === "hold" && !catchUp?.checked;
    button.disabled = changed || expired || fields.hidden;
    if (changed) {
      result.textContent = "邮件与看板日期不同，已暂停计算。请核对最新邮件，不要照旧单操作。";
      box.scrollIntoView();
    } else {
      result.textContent = expired ? "本次交易时段已过，请等最新信号。" : "";
    }
    return !button.disabled;
  }
  window.addEventListener("hashchange", checkDate);
  window.addEventListener("pageshow", checkDate);
  const until = Date.parse(expiry) - Date.now();
  if (until > 0 && until < 2147483647) setTimeout(checkDate, until + 1);
  checkDate();
  box.addEventListener("input", checkDate);
  button.addEventListener("click", () => {
    if (!checkDate()) return;
    const data = {event, asset};
    for (const field of box.querySelectorAll("input,select")) {
      if (!field.reportValidity()) return;
      data[field.name] = field.type === "checkbox" ? field.checked : field.value;
    }
    try {
      const {orders, notes, remaining} = planOrders(data);
      const lines = orders.map(o => "买入 " + o.asset + " " + o.shares + " 股 · 约 " + money.format(o.amount));
      if (orders.length) lines.push("预计剩余现金 " + money.format(remaining) + "（扣费前）");
      result.textContent = [...lines, ...notes].join("\n");
    } catch (err) {
      result.textContent = err.message;
    }
  });
}
