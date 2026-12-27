const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const assistant = require("../utils/member-assistant");
const root = path.resolve(__dirname, "..");
const read = file => fs.readFileSync(path.join(root, file), "utf8");
const me = { member: { member_id: 12, class_name: "示例班", study_group_name: "示例组", join_date: "2025-03-15" },
  identities: { operations: { display_name: "internal-only" } } };
const credits = { total_points: "68.90", current_learning_year: 2, current_learning_year_points: "17.50",
  current_learning_year_completed_days: 4, recent_entries: [{ action: "internal-only" }] };

function harness(handler, token = "account-a", managed = false) {
  const app = { globalData: { personSessionToken: token }, clearPersonSession() { this.globalData.personSessionToken = ""; } };
  const calls = [], links = [];
  const session = { exports: {} };
  vm.runInNewContext(read("utils/page-session.js"), { module: session, getApp: () => app });
  let page;
  const wx = { navigateTo: opts => links.push(opts.url), reLaunch: opts => links.push(opts.url), showToast() {} };
  const request = async (url, options) => {
    calls.push({ url, auth: options.auth });
    if (managed) return handler(url, options);
    assert.equal(options.method, undefined);
    assert.equal(options.data, undefined);
    if (url === "/api/v1/wechat/me" && handler !== null) return { data: me };
    return { data: await handler(url) };
  };
  vm.runInNewContext(read("utils/assistant-controller.js"), {
    module: { set exports(value) { page = value; } }, getApp: () => app, wx,
    require: id => id.endsWith("page-session") ? session.exports : id.endsWith("member-assistant") ? assistant :
      id.endsWith("assistant-scene") ? require("../utils/assistant-scene") : id.endsWith("assistant-dialog") ? require("../utils/assistant-dialog") : { request }
  });
  page.setData = patch => Object.assign(page.data, patch);
  page.onShow();
  const last = () => page.data.messages.at(-1);
  const open = () => page.open({ currentTarget: { dataset: { id: last().id, url: "untrusted" } } });
  return { app, page, calls, links, last, open, wx };
}

test("fee, chapter follow-up, application image and new handoff never submit the transcript", async () => {
  const entries = require("../utils/service-knowledge").map(r => ({ ...r, audience: "public" }));
  const sent = [];
  const h = harness((url, opts) => {
    if (url.endsWith("/public")) return {success: true, data: {version: 1, entries, terms: ["费用", "入塾", "申请码", "条件"]}};
    if (url.endsWith("/consult")) {
      sent.push(opts.data);
      return { success: true, data: {topic: opts.data.words.includes("条件") ? "eligible" : "join"} };
    }
    if (url.endsWith("/enrollment")) return {success: true, data: {available: true, options: [
      {name: "示例塾", id: "example", price: "3800元/人/年", renewal: true},
      {name: "测试塾", id: "test", price: "5200元/人/年", renewal: true}
    ]}};
    if (url.endsWith("/code")) return {success: true, data: {image: "YWJj", mime: "image/jpeg"}};
    if (url.endsWith("/portal")) return {success: true, data: {enrollment_available: true, enrollment_entry: {handoff_token:"short-lived"}}};
    assert.fail(url);
  }, "account", true);
  h.page.onLoad();
  await new Promise(setImmediate);
  await h.page.ask("入塾费用多少");
  assert.match(h.last().text, /3800/);
  assert.match(h.last().text, /5200/);
  await h.page.ask("示例塾呢");
  assert.doesNotMatch(h.last().text, /5200/);
  await h.page.ask("发我一下申请码");
  assert.match(h.last().image, /^data:image/);
  assert.match(h.last().text, /示例塾/);
  await h.page.apply({currentTarget:{dataset:{id:h.last().id}}});
  assert.equal(h.links[0], "/pages/enrollment/index?token=short-lived&target=example");
  assert.equal(sent.at(-1).previous, "price");
  await h.page.ask("示例朋友想进来，有啥条件呀");
  assert.equal(h.last().text, entries.find(row => row.id === "eligible").answer);
  assert.doesNotMatch(JSON.stringify(sent), /示例|朋友|发我一下|short-lived/);
  h.page.reset();
  await h.page.ask("发我一下申请码");
  assert.equal(h.last().target, "");
});

test("guest fee and code do not rely on the model or successful image download", async () => {
  const h = harness(url => {
    if (url.endsWith("/code")) throw Error("provider timeout");
    return {available: true, options:[{name:"示例塾",id:"one",price:"2800元/人/年",renewal:true}]};
  }, "");
  await h.page.ask("入塾费用多少");
  assert.match(h.last().text, /2800/);
  await h.page.ask("发我一下申请码");
  assert.match(h.last().text, /直接填写/);
  assert.equal(h.last().apply, true);
  assert.ok(h.calls.every(r => r.url.includes("/enrollment")));
});

test("managed public answers and opt-in feedback do not forward the original conversation", async () => {
  const entries = require("../utils/service-knowledge").map(r => ({ ...r, audience: "public" }));
  entries.push({ ...entries[0], id: "faq" + "a".repeat(32), question: "如何查看学习笔记", aliases: [], answer: "新发布内容" });
  assert.equal(assistant.publicGuide({ version: 1, entries: [...entries, {audience: "operator"}] }), undefined);
  const sent = [];
  const h = harness((url, opts) => {
    if (url.endsWith("/public")) return {success: true, data: {version: 1, entries}};
    sent.push({url, ...opts});
    return {success: true};
  }, "test", true);
  h.app.globalData.environment = "PRODUCTION";
  h.page.onLoad();
  assert.equal(h.page.data.downloads, true);
  await new Promise(setImmediate);
  await h.page.ask("如何查看学习笔记");
  assert.equal(h.last().text, "新发布内容");
  await h.page.ask("原始对话不上传");
  assert.equal(h.last().feedback, true);
  assert.equal(sent.length, 0);
  let box;
  h.wx.showModal = opts => { box = opts; };
  h.page.feedback();
  await box.success({confirm: false});
  assert.equal(sent.length, 0);
  h.page.feedback();
  await box.success({confirm: true, content: "如何借阅书籍"});
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{url: "/api/v1/knowledge/feedback/member",
    method: "POST", auth: true, data: {question: "如何借阅书籍"}}]);
});

test("all bound members can select another class, year, month and meeting material without sending chat", async () => {
  const file = (n, props) => ({file_id:"doc" + String(n).padStart(29, "a"), ext:"pptx", class_name:"远山班",
    study_year:2, study_month:3, material:"PPT", meeting:"班会", byte_size:3000, ...props});
  const rows = [file(1), file(2,{study_year:1}), file(3,{study_month:2}), file(4,{class_name:"示例班"}),
    file(5,{material:"流程", ext:"pdf"}), file(6,{meeting:"小组学习会"}), file(7,{file_id:"../other"})];
  const h = harness(url => url.endsWith("/materials") ? rows : {base64:"YQ=="});
  h.app.globalData.environment = "PRODUCTION";
  const q = "下载远山班第二学年第三个月的班会流程、PPT";
  const guest = harness(null, "");
  await guest.page.ask(q);
  assert.equal(guest.last().link, "bind");
  assert.equal(guest.calls.length, 0);
  await h.page.ask(q);
  assert.deepEqual(h.last().files.map(r => r.id), [rows[0].file_id, rows[4].file_id]);
  assert.deepEqual(h.calls,[{url:"/api/v1/knowledge/materials",auth:true}]);
  const event = id => ({currentTarget:{dataset:{id:h.last().id, file:id}}});
  await h.page.download(event("untrusted"));
  assert.equal(h.calls.length, 1);
  const opened = [];
  Object.assign(h.wx, {showLoading(){}, hideLoading(){}, env:{USER_DATA_PATH:"tmp"},
    getFileSystemManager:()=>({writeFile: opts => opts.success(),unlink(){}}),
    openDocument: opts => opened.push(opts)});
  await h.page.download(event(rows[0].file_id));
  assert.equal(opened[0].showMenu, true);
  assert.equal(opened[0].fileType, "pptx");
  assert.equal(h.calls[1].url, "/api/v1/knowledge/materials/" + rows[0].file_id);
  await h.page.ask("那PPT呢？");
  assert.deepEqual(h.last().files.map(r => r.id), [rows[0].file_id]);
  await h.page.ask("第二个月呢？");
  assert.deepEqual(h.last().files.map(r => r.id), [rows[2].file_id]);
  await h.page.ask("远山班第3个月的小组学习会课件");
  assert.deepEqual(h.last().files.map(r => r.id), [rows[5].file_id]);
  await h.page.ask("本班班会资料下载");
  assert.deepEqual(h.last().files.map(r => r.id), [rows[3].file_id]);
  await h.page.ask("下载未知班的班会PPT");
  assert.match(h.last().text, /暂未找到/);
  await h.page.ask("班会和小组学习会资料下载");
  assert.equal(h.last().files.length, 5);
  h.page.nextFiles(event());
  assert.equal(h.last().files.length, 6);
  h.app.globalData.personSessionToken = "other-account";
  await h.page.download(event(rows[0].file_id));
  assert.equal(opened.length, 1);
  assert.ok(h.calls.every(r => r.auth && !r.url.includes("班")));
});

test("home and all answer actions point to registered self-service pages", () => {
  const routes = JSON.parse(read("app.json")).pages;
  assert.ok(routes.includes("pages/assistant/index"));
  assert.match(read("pages/home/index.wxml"), /bindtap="openAssistant"/);
  assert.match(read("pages/home/index.js"), /\/pages\/assistant\/index/);
  for (const [, url] of Object.values(assistant.links)) {
    assert.ok(routes.includes(url.slice(1).split("?")[0]));
    assert.doesNotMatch(url, /operations|staff|legacy|enrollment/);
  }
  for (const topic of assistant.topics) {
    for (const q of topic.questions) assert.notEqual(assistant.intentOf(q), "unknown", q);
  }
});

test("offline guidance, sensitive input and other people's questions make no calls", async () => {
  const h = harness(null, "");
  for (const q of ["怎么签到", "我签到失败了", "空巴需要单独签到吗", "怎么绑定身份", "学习视频在哪里看",
    "学分怎么算", "学分没有到账", "更新自评", "不知道问什么", "我有多少学分"]) {
    await h.page.ask(q);
    assert.ok(h.last().text);
  }
  assert.equal(h.last().link, "bind");
  for (const q of ["帮我查询李四的学分", "张三学长有多少学分", "全班排名", "导出名单", "帮我签到"]) {
    await h.page.ask(q);
    assert.match(h.last().text, /本人/);
    assert.equal(h.last().link, "");
  }
  const number = "8".repeat(11);
  await h.page.ask("我的学分 " + number);
  assert.ok(!JSON.stringify(h.page.data).includes(number));
  assert.equal(h.calls.length, 0);
});

test("guide distinguishes check-in receipts and the two resource sections without fetching personal details", async () => {
  const h = harness(null);
  await h.page.ask("今天是否已经签到？");
  assert.match(h.last().text, /对应场次查看/);
  assert.equal(h.last().link, "checkin");
  await h.page.ask("资料在哪里找？");
  assert.match(h.last().text, /三年学习视频/);
  await h.page.ask("班组委资料在哪里？");
  assert.match(h.last().text, /班组委运营资料/);
  h.open();
  assert.deepEqual(h.links, ["/pages/resources/index"]);
  assert.equal(h.calls.length, 0);
});

test("open check-in events use public read only and exclude other statuses", async () => {
  const h = harness(() => ({ events: [
    { event_id: "1", lifecycle_status: "CONFIRMED", checkin_status: "open", title: "班级学习日", session_code: "MORNING" },
    { event_id: "2", lifecycle_status: "CONFIRMED", checkin_status: "ended", title: "closed" },
    { event_id: "3", lifecycle_status: "DRAFT", checkin_status: "open", title: "draft" },
    { event_id: "0", lifecycle_status: "CONFIRMED", checkin_status: "open", title: "invalid" }
  ] }), "");
  await h.page.choose({ currentTarget: { dataset: { question: "现在有哪些场次可以签到？" } } });
  assert.match(h.last().text, /班级学习日 · 上午/);
  assert.doesNotMatch(h.last().text, /closed|draft|invalid/);
  assert.deepEqual(h.calls, [{ url: "/api/v1/wechat/checkin/open-events", auth: false }]);
  h.open();
  assert.deepEqual(h.links, ["/pages/checkin/events"]);
});

test("bound account reads only its own display values through fixed GET routes", async () => {
  const h = harness(url => url.endsWith("/credit-summary") ? credits
    : { current_learning: [{ plan_name: "经营实践", cycle_index: 2 }] });
  await h.page.ask("我属于哪个小组？");
  assert.match(h.last().text, /示例班.*\n.*示例组.*\n.*2025年3月/);
  await h.page.ask("我在第几个学习周期");
  assert.match(h.last().text, /经营实践 · 第 2 学习周期/);
  h.page.edit({ detail: { value: "我有多少学分" } });
  await h.page.send();
  assert.match(h.last().text, /68分.*\n第二年度 · 17分/);
  assert.match(h.last().text, /还差 8 次/);
  h.open();
  assert.deepEqual(h.links, ["/pages/credits/index"]);
  await h.page.ask("那本学年呢？");
  assert.match(h.last().text, /第二年度/);
  assert.doesNotMatch(JSON.stringify(h.page.data), /internal-only|account-a/);
  assert.ok(h.calls.every(r => r.auth && /^\/api\/v1\/wechat\/(me|credit-summary|learning-summary)$/.test(r.url)));
});

test("follow-ups use the previous participation kind, year and matching detail link", async () => {
  const h = harness(() => ({ records: [{ title: "教学研讨", occurred_at: "2025-04-18" }],
    total: 1, learning_count: 1, activity_count: 0 }));
  await h.page.ask("最近参加了哪些学习？");
  assert.match(h.last().text, /1 条学习记录.*\n2025年4月18日/);
  await h.page.ask("那去年呢？");
  const year = new Date(Date.now() + 8 * 3600000).getUTCFullYear() - 1;
  assert.match(h.calls.at(-1).url, new RegExp("kind=learning.*year=" + year + "$"));
  h.open();
  assert.equal(h.links[0], "/pages/history/index?kind=learning&year=" + year);
  await h.page.ask("那活动呢？");
  await h.page.ask("那今年呢？");
  assert.match(h.calls.at(-1).url, /kind=activity.*year=/);
  h.page.reset();
  await h.page.ask("那去年呢？");
  assert.match(h.last().text, /不能准确回答/);
});

for (const operation of ["hide", "switch", "clear"]) {
  test(operation + " stops a late private response and clears the question", async () => {
    let resolve;
    const h = harness(() => new Promise(done => { resolve = done; }));
    const pending = h.page.ask("我的学分");
    await new Promise(setImmediate);
    await h.page.ask("我的班级");
    assert.equal(h.calls.length, 2);
    if (operation === "switch") h.app.globalData.personSessionToken = "account-b";
    else if (operation === "hide") h.page.onHide();
    else h.page.reset();
    resolve(credits);
    await pending;
    assert.equal(h.page.data.messages.length, 0);
    assert.equal(h.page.data.busy, false);
    assert.equal(h.page.data.draft, "");
  });
}

test("session rejection removes earlier answers and server errors do not invent values", async () => {
  const h = harness(() => { throw Object.assign(new Error("internal-only"), { statusCode: 401 }); });
  await h.page.ask("我的班级");
  await h.page.ask("我的学分");
  assert.equal(h.last().link, "bind");
  assert.equal(h.app.globalData.personSessionToken, "");
  assert.doesNotMatch(JSON.stringify(h.page.data), /internal-only|示例班/);
  const bad = harness(() => ({}));
  await bad.page.ask("我的学分");
  assert.match(bad.last().text, /无法核实/);
  await bad.page.ask("今天有哪些场次可以签到");
  assert.match(bad.last().text, /备用签到码/);
});

test("session without a member cannot load another identity's learning data", async () => {
  const calls = [];
  const result = await assistant.resolveAnswer("credits", "学分", async url => {
    calls.push(url);
    return { identities: { operations: { is_employee: true } } };
  }, true);
  assert.deepEqual(calls, ["/api/v1/wechat/me"]);
  assert.equal(result.link, "home");
});
