// Curated service answers and a fixed set of self-service queries. Free text stays on the device.
const { creditSummaryDisplay, integerPoints } = require("./credit-display");
const { historyPath, readHistory } = require("./participation-history");
const { checkinTarget, displayEvent } = require("./checkin");
const bundled = require("./service-knowledge");
const categories = [...new Set(bundled.map(row => row.category))];

function publicGuide(data) {
  if (!data || data.version !== 1 || !Array.isArray(data.entries)) return;
  const rows = data.entries;
  if (rows.length > 300 || !bundled.every(b => rows.some(r => r.id === b.id))) return;
  if (rows.every(r => r.audience === "public" && categories.includes(r.category)
      && (bundled.some(b => b.id === r.id) || /^faq[a-f0-9]{32}$/.test(r.id))
      && [r.question, r.answer, r.source].every(s => typeof s === "string" && s)
      && Array.isArray(r.aliases) && Array.isArray(r.follow)
      && [...r.aliases, ...r.follow].every(s => typeof s === "string")
      && (!r.link || Object.prototype.hasOwnProperty.call(links, r.link)))) return rows;
}
const normalize = text => text.replace(/[\s，。？！?!：:,.]/g, "")
  .replace(/^(?:小塾|你好|您好|请问一下|请问|我想问一下|请教一下|我想知道|麻烦你|帮我看看|能告诉我|想了解一下)+/, "")
  .replace(/[啊呀嘛呢]+$/, "");

function searchGuide(question, entries = bundled) {
  const query = normalize(question);
  const explicit = /^(知识库|服务指南)/.test(query);
  const term = normalize(query.replace(/^(知识库|服务指南)/, ""));
  if (explicit && !term) return reply("请选择分类，或输入「知识库」加关键词查找问题。", "", categories);
  const matches = [];
  for (const row of entries) {
    const phrases = [row.question, ...row.aliases].map(normalize);
    if (phrases.includes(term)) return row.id;
    if (term === row.category || (explicit && phrases.some(p => p.includes(term)))) matches.push(row.question);
  }
  if (matches.length) return reply("点选问题查看解答。", "", matches);
  if (explicit) return reply("暂未找到相关指南，请换个关键词或向工作人员核实。", "", categories);
  return null;
}

const links = {
  bind: ["去绑定身份", "/pages/identity/bind"],
  home: ["返回首页", "/pages/home/index"],
  checkin: ["打开今日签到", "/pages/checkin/events"],
  learning: ["打开我的学习", "/pages/learning/index"],
  credits: ["查看学分明细", "/pages/credits/index"],
  profile: ["查看我的成长", "/pages/profile/index"],
  history: ["全部学习记录", "/pages/history/index?kind=learning"],
  activity: ["全部活动记录", "/pages/history/index?kind=activity"],
  resources: ["打开学习资源中心", "/pages/resources/index"]
};

const topics = [
  { name: "签到服务", questions: ["现在有哪些场次可以签到？", "现场怎么签到？", "签到失败怎么办？", "空巴需要单独签到吗？"] },
  { name: "学习与学分", questions: ["我有多少学分？", "我最近参加了哪些学习？", "我在第几个学习周期？", "学习视频在哪里看？"] },
  { name: "个人服务", questions: ["我在哪个班和小组？", "我参加过哪些活动？", "怎么绑定身份？", "如何更新教学目标自评？"] }
];

const sensitive = /(?:\d[\s\-()]*){7}|[a-z0-9._+-]+@|https?:\/\/|密码|验证码|身份证|密钥|令牌|银行卡|[A-Za-z0-9_-]{25,}/i;
function safe(value) {
  if (typeof value !== "string" || sensitive.test(value)) return "";
  return value.replace(/[\r\n\t]+/g, " ").trim().slice(0, 54);
}
function reply(text, link = "", follow = [], source = "服务指南") {
  return { text, link, action: link ? links[link][0] : "", follow, source };
}
const bind = () => reply("先绑定学长身份，就能查看自己的资料和学习记录。请只在绑定页面填写姓名和登记手机号。", "bind", ["怎么绑定身份？"]);
const general = () => reply("我还不能准确回答这个问题。可以换个说法，或向班级负责人、现场工作人员核实。", "", ["现场怎么签到？", "我的学分", "学习资料在哪里？"]);

function intentOf(question, last = "", entries = bundled) {
  const q = question.replace(/[\s。？！?，,！]/g, "");
  if (sensitive.test(question)) return "sensitive";
  if (last === "materials" && /^(那|换成|再来|再给我|还有)?(第?[0-9一二两三四五六七八九十]+个?月|小组学习会|班会|流程|课件|讲义|pptx?)(呢|的呢|吧)?$/i.test(q)) return "materials";
  if (["checkin", "receipt"].includes(last) && /^(那|要是|如果)?(失败|没成功|没签上|漏签)(了|怎么办|呢)*$/.test(q)) return "rescue";
  if (last === "join" && /^(那)?(要|需要)?(准备|带)(什么|啥|哪些)(材料|资料)?(呢)?$/.test(q)) return "joinMaterials";
  if (!/班组委|运营|内部|通讯录|名单|学分|记录|手机|他人|代签/.test(q)
      && (/pptx?|资料下载|下载.*(流程|课件|讲义|学习资料)|(?:班会|小组学习会|小组会).*(流程|课件|资料|讲义|下载)|下载.*(?:班会|小组学习会|小组会)/i.test(q))) return "materials";
  const match = searchGuide(question, entries);
  if (match) return typeof match === "string" ? match : "directory";
  if (/代签|帮我签到|帮他签到|替.*签到|帮.*(改|补|删|提交|报名)|导出|名单|统计全|全班|全组|排名|他人|其他学长|别人|同学的|[他她]的|谁的|学长.*(学分|班级|记录|手机|资料)|通讯录|联系方式|关怀备注|后台权限|续费情况/.test(q)) return "private";
  if (/的(学分|班级|小组|学习记录|参加记录)/.test(q)
      && !/我(自己)?的|本人(的)?|自己(的)?|本学年|今年|去年|最近/.test(q)) return "private";
  if (/入塾时间|我.*什么时候.*入塾|我.*哪年.*入塾/.test(q)) return "profile";
  if (/解绑|解除绑定|取消绑定|换微信|重新绑定/.test(q)) return "unbind";
  if (/绑定|登录|登陆|身份验证/.test(q)) return "bind";
  if (/入塾|加入江南|加入塾|申请入学/.test(q)) return "join";
  if (/续费|缴费|会费|多少钱|退款/.test(q)) return "fees";
  if (/报名/.test(q)) return "signup";
  if (/空巴|订餐/.test(q)) return "konpa";
  if (/签到|补签|漏签|忘签|没签|签不了|签不上|扫不了|无法扫码|扫码失败|今天.*(场次|活动)/.test(q)) {
    if (/失败|补签|漏签|忘签|忘了|没签|不成功|未到|无法|扫不了|不了|没显示|不显示|找不到|不上|出错|没反应/.test(q)) return "rescue";
    if (/我.*签.*(过|成功|了没|了吗)|我的签到|签到记录|签到结果|签到成功了吗|是否.*签到|有没有签到/.test(q)) return "receipt";
    if (/今天|今日|现在|有哪些|哪些场|几点|当前/.test(q) && !/怎么|如何/.test(q)) return "events";
    return "checkin";
  }
  if (/找不到.*学分|学分.*(没|未|不对|少了|有误|错误|去哪了)|怎么没有学分/.test(q)
      || (last === "credits" && /没到账|怎么少了|没入账/.test(q))) return "missingCredit";
  if (/学分.*(规则|怎么算|如何算|怎么计算|怎么累积|怎么获得|哪里查|在哪看)|学年.*(怎么算|怎么划分|多久|清零)|每学年/.test(q)) return "creditRules";
  if (/学分|积分|第几学年|本学年.*学习日|还差几次|几次.*下一学年/.test(q)
      || (last === "credits" && /本学年|当前学年|累计|明细|总共/.test(q))) return "credits";
  if (/网盘|班组委.*(资料|视频|培训)|运营(资料|视频)|志愿者培训/.test(q)) return "committee";
  if (/视频|资料库|学习资料|资料入口|资源|课件|回放|教材|找资料|^资料(在哪|怎么|呢|$)/.test(q)) return "resources";
  if (/教学目标|自评/.test(q)) return "goals";
  if (/志工|志愿者|学习会登记/.test(q)) return "volunteer";
  if (/学习周期|学习计划|学习进度|第几期|学习安排|当前学习/.test(q)) return "cycle";
  if (/^(你知道|你还记得)?我是谁(吗)?$/.test(q)) return "profile";
  if (/班级|哪个班|几班|哪个组|哪个小组|几组|我的小组|我在.*组|入册时间|我的资料|我的成长/.test(q)) return "profile";
  if (/活动记录|参加.*活动|活动.*(次数|几次)|活动呢/.test(q)) return "activity";
  if (/学习记录|参加.*(学习|课程)|上次.*学习|最近.*学|学习.*(次数|几次)|学了几次|学习呢|我的学习/.test(q)) return "history";
  if (/^(那|我)?(今年|去年|最近|一共|有几次|总共|全部)(呢|的呢|多少次)?$/.test(q)
      && (last === "history" || last === "activity")) return last;
  if (/^(你好|您好|小塾|帮助|你能做什么|在吗|怎么用|菜单)$/.test(q)) return "hello";
  if (/^(谢谢|多谢|谢谢小塾|好的)$/.test(q)) return "thanks";
  return "unknown";
}

function guide(intent, signedIn, entries) {
  const item = entries.find(row => row.id === intent);
  if (item) {
    let link = item.link;
    if (link === "bind" && signedIn) link = "home";
    if (link && !signedIn && !["home", "checkin"].includes(link)) link = "bind";
    return reply(item.answer, link, item.follow, item.source);
  }
  switch (intent) {
    case "sensitive": return reply("请勿在问答中填写手机号、密码、证件号或验证码。可以只描述您遇到的问题。");
    case "private": return reply("我只能协助您查看本人信息，不能查询其他人的资料、替您提交申请或代签。", "", ["我的学习记录", "现场怎么签到？"]);
    case "hello": return reply("学长好！我能解答签到、身份绑定和学习服务问题，也能帮您查自己的学分、班级和参与记录。", "", ["今天有哪些签到场次？", "我的学分", "我在哪个班？"]);
    case "thanks": return reply("不客气，学长。祝您学习顺利！");
    case "unknown": return general();
    default: return null;
  }
}

function studyNumber(value) {
  if (/^\d+$/.test(value)) return Number(value);
  if (value === "两") return 2;
  if (value === "十一" || value === "十二") return value === "十一" ? 11 : 12;
  return "〇一二三四五六七八九十".indexOf(value);
}

async function findMaterials(question, get, previous) {
  const q = question.replace(/\s/g, "");
  const month = q.match(/第?([0-9一二两三四五六七八九十]+)个?月/);
  const year = q.match(/第?([0-9一二两三四五六七八九十]+)学年/);
  const context = previous && /^(那|换成|再来|再给我|还有)|呢[？?。]*$|^(pptx?|课件|讲义|流程)$/i.test(q) ? previous : {};
  const m = month ? studyNumber(month[1]) : context.m, y = year ? studyNumber(year[1]) : context.y;
  if ((month && !(m >= 1 && m <= 12)) || (year && !(y >= 1 && y <= 3))) {
    return reply("请按学习进度填写第 1 至 3 学年、第 1 至 12 个月。");
  }
  const rows = await get("/api/v1/knowledge/materials", true);
  const kinds = ["流程", "讲义"].filter(kind => q.includes(kind));
  if (/ppt|课件/i.test(q)) kinds.push("PPT");
  if (!kinds.length && context.kinds && !q.includes("资料")) kinds.push(...context.kinds);
  let group = /小组学习会|小组会/.test(q), meeting = q.includes("班会");
  if (!group && !meeting && context.kinds) ({group, meeting} = context);
  const own = /本班|我们班|我的班/.test(q);
  const names = new Set(rows.map(row => row.class_name).filter(Boolean));
  const named = [...names].filter(name => q.includes(name)).sort((a,b) => b.length - a.length)[0];
  const explicit = own || Boolean(named) || /班/.test(q.replace(/班会|班级|跨班|全班|各班|不限班/g, ""));
  const className = own ? (await get("/api/v1/wechat/me", true)).member.class_name : explicit ? named : context.className;
  const specified = explicit || context.specified;
  const filters = { className, specified, m, y, group, meeting, kinds };
  const matches = [];
  for (const row of rows) {
    if (!/^doc[a-f0-9]{29}$/.test(row.file_id) || !["pptx","docx","pdf"].includes(row.ext)) continue;
    if (m && row.study_month !== m || y && row.study_year !== y) continue;
    if (group !== meeting && row.meeting !== (group ? "小组学习会" : "班会")) continue;
    if (kinds.length && !kinds.includes(row.material)) continue;
    if (row.class_name && ((specified && className !== row.class_name) || q.includes("通用"))) continue;
    const label = (safe(row.class_name) || (row.class_name ? "指定班级" : "通用")) + " · 第" +
      row.study_year + "学年第" + row.study_month + "个月\n" + row.meeting + row.material +
      " · " + row.ext.toUpperCase() + " · " + Math.ceil(row.byte_size / 1024) + " KB";
    matches.push({ id: row.file_id, ext: row.ext, label, common: !row.class_name });
  }
  if (!matches.length) return { ...reply("暂未找到已发布的资料。请核对班级全名、学年和学习月份，或联系运营人员补充。", "", ["班会资料下载", "小组学习会资料下载"], "学习资料"), filters };
  if (specified) matches.sort((a,b) => Number(a.common) - Number(b.common));
  const hint = specified && matches[0].common ? "该班暂无匹配的专用资料，以下为通用版。" : "";
  return { ...reply(hint + "找到 " + matches.length + " 份资料。点按下载并打开，可通过右上角菜单保存或转发。", "", [], "学习资料"),
    filters, files: matches.slice(0, 5), more: matches.length > 5, remaining: matches.slice(5) };
}

async function resolveAnswer(intent, question, get, signedIn, entries = bundled, filters) {
  if (intent === "materials") return signedIn ? findMaterials(question, get, filters) : bind();
  if (intent === "directory") return searchGuide(question, entries);
  const faq = guide(intent, signedIn, entries);
  if (faq) return faq;
  if (intent === "events") {
    const data = await get("/api/v1/wechat/checkin/open-events", false);
    if (!data || !Array.isArray(data.events)) throw new Error("events");
    const open = data.events.filter(e => e && e.lifecycle_status === "CONFIRMED" && e.checkin_status === "open"
      && checkinTarget({ event_id: e.event_id })).map(displayEvent);
    const lines = open.slice(0, 4).map(e => [safe(e.title) || "活动", safe(e.session_name)].filter(Boolean).join(" · "));
    return reply(open.length ? "当前有 " + open.length + " 个场次开放签到。\n" + lines.join("\n")
      : "当前没有开放签到的场次。稍后可以在「今日签到」刷新查看。", "checkin", ["现场怎么签到？", "签到失败怎么办？"], "今日签到");
  }
  if (!signedIn) return bind();
  const me = await get("/api/v1/wechat/me", true);
  const member = me && me.member;
  if (!member || !member.member_id) return reply("当前微信没有可用的学长身份。请回首页核对绑定，必要时联系工作人员。", "home");
  switch (intent) {
    case "profile": {
      const date = /^(\d{4})(?:-(\d\d))?/.exec(member.join_date || member.study_start_date || "");
      return reply("班级 · " + (safe(member.class_name) || "暂未关联") + "\n小组 · " +
        (safe(member.study_group_name) || "暂未关联") + (date ? "\n入塾时间 · " + date[1] + "年" + (date[2] ? Number(date[2]) + "月" : "") : ""),
        "profile", ["我在第几个学习周期？", "我的学分"], "我的成长");
    }
    case "credits": {
      const raw = await get("/api/v1/wechat/credit-summary", true);
      if (!raw || integerPoints(raw.total_points) === null) throw new Error("credits");
      const sum = creditSummaryDisplay(raw);
      const lines = ["累计已入账 " + sum.totalPointsLabel + "。"];
      if (sum.hasCurrentLearningYear) {
        lines.push(sum.currentLearningYearLabel + " · " + sum.currentLearningYearPointsLabel);
        if (sum.hasLearningYearProgress) {
          const days = raw.current_learning_year_completed_days;
          lines.push("本学年班级已完成 " + days + " / 12 次学习日。");
          if (days >= 0 && days < 12) lines.push("距离下一学年还差 " + (12 - days) + " 次学习日。");
        }
      } else lines.push("学习年度待配置，已入账学分计入累计总分。");
      if (raw.has_unallocated_learning_year_credits) lines.push("有学分待补充年度归属。");
      if (/今年|去年|20\d\d年/.test(question)) lines.push("以上按学习年度展示，不能据此确定自然年学分。");
      return reply(lines.join("\n"), "credits", ["学分怎么算？", "学分没有到账怎么办？"], "我的学习");
    }
    case "cycle": {
      const data = await get("/api/v1/wechat/learning-summary", true);
      if (!data || !Array.isArray(data.current_learning)) throw new Error("cycle");
      const rows = data.current_learning.slice(0, 3).map(item => [safe(item.class_name), safe(item.group_name),
        safe(item.plan_name), Number.isInteger(item.cycle_index) && item.cycle_index > 0 ? "第 " + item.cycle_index + " 学习周期" : "",
        safe(item.status_name)].filter(Boolean).join(" · ")).filter(Boolean);
      return reply(rows.join("\n") || "暂未查到当前学习安排。", "learning", ["学习视频在哪里看？", "我的学习记录"], "我的学习");
    }
    case "history":
    case "activity": {
      const kind = intent === "history" ? "learning" : "activity";
      const category = kind === "learning" ? "学习" : "活动";
      const thisYear = new Date(Date.now() + 8 * 3600000).getUTCFullYear();
      const exact = /((?:19|20)\d{2})年/.exec(question);
      const year = exact ? Number(exact[1]) : /去年/.test(question) ? thisYear - 1 : /今年/.test(question) ? thisYear : "";
      const data = readHistory(await get(historyPath({ kind, year, pageSize: 3 }), true));
      const lines = data.records.slice(0, 3).map(item => item.occurredAtLabel + " · " + (safe(item.title) || category));
      const result = reply((year ? year + " 年" : "累计") + "有 " + data.total + " 条" + category + "记录。" +
        (lines.length ? "\n" + lines.join("\n") : ""), intent, ["那今年呢？", "那去年呢？"], "我的成长");
      if (year) {
        result.action = "查看 " + year + " 年" + category + "记录";
        result.year = year;
      }
      return result;
    }
    default: return general();
  }
}

module.exports = { topics, links, safe, intentOf, resolveAnswer, reply, bind, publicGuide };
