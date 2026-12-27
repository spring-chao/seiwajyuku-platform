// The cloud receives allowlisted terms and a public topic only. No message or session history.
const money = /入塾金额|缴费金额|费用标准|学费|会费|年费|入塾费|续费|学员费|费用|价格|收费|交多少钱|多少钱|多钱|怎么收费|贵不贵|要交多少|要花多少|多少元|免费/;
const code = /申请码|入塾码|入塾二维码|入塾申请表|入塾链接|申请链接|入塾入口|申请入口|入塾.*(发.*码|扫码)|给我.*申请表/;
const related = ["price", "applyCode", "fees", "join", "target", "joinMaterials", "eligible"];
const forbidden = new Set(["sensitive","private","materials","directory","events","credits","profile",
  "history","activity","cycle","receipt","hello","thanks"]);
const service = "/api/v1/knowledge/";

function enrollmentIntent(question, last, options = []) {
  const q = question.replace(/[\s，。？！?！,]/g, "");
  if (code.test(q)) return "applyCode";
  if (/退费|退款|银行|收款|转账|发票|缴费说明/.test(q)) return "";
  if (money.test(q) && !/空巴|聚餐|活动|课程|停车|交通|餐费|酒店/.test(q)) return "price";
  if (related.includes(last)) {
    if (/^(那|再)?(发|给|要|来|拿|求|申请|怎么).{0,6}(码|二维码|链接|表格|入口)(呢|吧|吗)?$/.test(q)) return "applyCode";
    if (/^(那|要|得|交|需要|大概)*(多少|贵吗|花多少|交多少|一年呢)(钱|呢|啊)?$/.test(q)) return "price";
    if (options.some(r => q.replace(/^那|呢$/g, "") === r.name.replace(/塾$/, "") || q.includes(r.name))) {
      return last === "applyCode" ? "applyCode" : "price";
    }
  }
  return "";
}

function termsOf(question, terms) {
  const words = [];
  for (let i = 0; i < question.length && words.length < 24;) {
    const word = terms.find(t => question.startsWith(t, i));
    if (word) words.push(word);
    i += word ? word.length : 1;
  }
  return words;
}

async function classify({ question, local, last, guide, terms, signedIn, request, options, current }) {
  if (forbidden.has(local) || /^faq[a-f0-9]{32}$/.test(local)) return local;
  const direct = enrollmentIntent(question, last, options);
  if (!guide || !terms || /电话|姓名|手机|号码|名单|联系方式|查号|我的记录/.test(question)) return direct || local;
  const words = termsOf(question, terms);
  if (!words.length) return direct || local;
  const allowed = id => id === "applyCode" || id === "price" || guide.some(row => row.id === id);
  try {
    const data = { words, previous: allowed(last) ? last : "" };
    if (!signedIn) {
      const login = await new Promise((resolve, reject) => wx.login({ timeout: 3000, success: resolve, fail: reject }));
      if (!login.code || !current()) return direct || local;
      data.wx_login_code = login.code;
    }
    const reply = await request(service + "consult", { auth: signedIn, method: "POST", timeout: 10000, data });
    const chosen = reply && reply.success && reply.data && reply.data.topic;
    if (direct) return direct;
    if (allowed(chosen) && !/退费|退款|银行|转账|发票|缴费说明/.test(question)) {
      if (chosen === "applyCode" && !/码|链接|入口|表单|申请表/.test(question)) return local;
      if (chosen === "price" && /活动|餐费|空巴|聚餐|课程/.test(question)) return local;
      return chosen;
    }
  } catch (_) { /* Offline guidance and live enrollment remain independent. */ }
  return direct || local;
}

async function enrollmentReply(question, intent, previous, get) {
  const source = "入塾申请 · 当期缴费说明";
  const data = await get(service + "enrollment", false);
  const options = data.options;
  const selected = options.filter(r => question.includes(r.name.replace(/塾$/, "")));
  const target = selected.length === 1 ? selected[0] :
    !selected.length && !/全部|各塾|其他塾|哪个塾|哪些塾/.test(question) && options.find(r => r.id === previous);
  const rows = target ? [target] : selected.length ? selected : options;
  const context = { options, target: target ? target.id : "" };
  const base = { source, follow: [], context, apply: Boolean(data.available), target: context.target };
  if (intent === "applyCode") {
    if (!data.available) return { ...base, text: "公开入塾申请入口暂未开放，请联系拟加入的塾。" };
    const where = target ? "申请时请核对“" + target.name + "”。" : "请在表单中选择拟加入的塾。";
    let image = "";
    try {
      const code = await get(service + "enrollment/code", false);
      if (/^image\/(png|jpeg)$/.test(code.mime) && /^[A-Za-z0-9+/]+=*$/.test(code.image)) {
        image = "data:" + code.mime + ";base64," + code.image;
      }
    } catch (_) { /* A handoff can still be opened if the image provider fails. */ }
    return { ...base, image, source: "新学长入塾申请", text:
      (image ? "这是通用入塾申请码。也可以直接点下方按钮填写。" : "申请码图片暂时无法加载，请点下方按钮直接填写。") + where };
  }
  const price = r => r.price && (!/续费/.test(question) || r.renewal) ? r.price : "";
  const same = rows.length && price(rows[0]) && rows.every(r => price(r) === price(rows[0]) && rows[0].renewal === r.renewal);
  const text = same ? rows.map(r => r.name).join("、") + (rows[0].renewal ? "的入塾费和续费均为 " : "的入塾费为 ") + price(rows[0]) + "。"
    : rows.map(r => r.name + "　" + (price(r) || "暂未公布，请向该塾核实")).join("\n");
  return { ...base, text: text || "目前没有可核实的入塾费用，请联系拟加入的塾。",
    follow: data.available ? ["发我一下申请码", "入塾需要准备哪些资料？"] : [] };
}

module.exports = { classify, enrollmentIntent, enrollmentReply, termsOf };
