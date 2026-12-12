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
  const {event, percent} = data;
  if (!Number.isInteger(percent) || percent < 0 || percent > 90 ||
      !["hold","monthly","exit"].includes(event) || (event === "exit" && percent !== 0)) {
    throw Error("目标无效，请刷新页面。");
  }
  const cash = units(data.cash, 2) * (USD / 100n);
  const reserve = units(data.reserve, 2) * (USD / 100n);
  const positions = ["t", "b"].map((k, i) => {
    const digits = String(data[k + "Digits"]);
    const price = units(data[k + "Price"], 6);
    if (!/^[0-6]$/.test(digits) || price === 0n) throw Error("请填写正数报价，并核对可交易精度。");
    const held = units(data[k + "Shares"], 8);
    return {asset: i ? "BIL" : "TQQQ", held, price, step: 10n ** (8n - BigInt(digits)),
            value: held * price, weight: BigInt(i ? 100 - percent : percent)};
  });
  const orders = [], notes = [];
  let available = cash;
  const result = () => ({orders, notes, remaining: dollars(available)});
  if (event === "hold" && percent > 0) return result();
  if (event === "hold" && percent === 0 && positions[0].held === 0n && !data.finishExit) {
    if (cash) notes.push("防守中不追加投资。若刚卖完 TQQQ，勾选补买选项再计算。");
    return result();
  }
  const total = positions.reduce((sum, p) => sum + p.value, cash);
  if (total === 0n) return result();
  if (reserve >= total) throw Error("预留金额应小于本策略总资产。");
  const invest = total - reserve;
  for (const side of ["sell", "buy"]) {
    for (const p of positions) {
      const diff = invest * p.weight / 100n - p.value;
      if (side === "sell" ? diff >= 0n : diff <= 0n) continue;
      const all = side === "sell" && p.weight === 0n;
      let budget = side === "sell" ? -diff : diff;
      if (side === "buy" && budget > available - reserve) budget = available > reserve ? available - reserve : 0n;
      const qty = all ? p.held : budget / p.price / p.step * p.step;
      const amount = qty * p.price;
      if (!qty || (!all && amount < USD)) {
        notes.push(p.asset + " 可交易差额不足 1 美元或最小股数，已跳过。");
        continue;
      }
      if (all && (qty % p.step || amount < USD)) notes.push(p.asset + " 含尾数，请在券商核对能否全部卖出。");
      available += side === "sell" ? amount : -amount;
      orders.push({asset:p.asset, side, shares:shareText(qty), amount:dollars(amount), all});
    }
  }
  if (available < reserve) notes.push("余额低于预留值，请核对费用。");
  return result();
}

if (typeof module !== "undefined") module.exports = planOrders;
if (typeof document !== "undefined") {
  const box = document.querySelector("[data-orders]");
  const {event, percent, expiry} = box.dataset;
  const result = box.querySelector("output");
  const button = box.querySelector("button");
  const money = new Intl.NumberFormat("zh-CN", {style:"currency", currency:"USD"});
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
  window.addEventListener("pageshow", checkDate);
  const until = Date.parse(expiry) - Date.now();
  if (until > 0 && until < 2147483647) setTimeout(checkDate, until + 1);
  checkDate();
  box.addEventListener("input", checkDate);
  button.addEventListener("click", () => {
    if (!checkDate()) return;
    const data = {event, percent:Number(percent)};
    for (const field of box.querySelectorAll("input,select")) {
      if (!field.reportValidity()) return;
      data[field.name] = field.type === "checkbox" ? field.checked : field.value;
    }
    try {
      const {orders, notes, remaining} = planOrders(data);
      const lines = orders.map((o, i) =>
        (i + 1) + ". " + (o.side === "sell" ? "卖出 " : "买入 ") + o.asset + " " + o.shares +
        " 股" + (o.all ? "（全部）" : "") + " · 约 " + money.format(o.amount));
      if (!orders.length) lines.push("本次没有可执行的订单。");
      else lines.push("预计剩余现金 " + money.format(remaining) + "（扣费前）");
      result.textContent = [...lines, ...notes].join("\n");
    } catch (err) {
      result.textContent = err.message;
    }
  });
}
