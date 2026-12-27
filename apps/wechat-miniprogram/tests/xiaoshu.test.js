const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { sceneFor, pageIntent, jobPath } = require("../utils/assistant-scene");
const pages = require("../app.json").pages;

test("each route gets its own page hints or the dedicated chat", () => {
  for (const key of pages) {
    const markup = fs.readFileSync(path.resolve(__dirname, "../" + key + ".wxml"), "utf8");
    const route = key.slice(6);
    if (route === "assistant/index") {
      assert.ok(!markup.includes("<ask-xiaoshu"));
      continue;
    }
    assert.deepEqual(markup.match(/<ask-xiaoshu[^>]+>/g), ['<ask-xiaoshu route-key="' + route + '" />']);
    const scene = sceneFor(route);
    assert.equal(pageIntent(scene, scene.prompts[0]), "pageHelp");
    if (route !== "home/index") assert.notEqual(scene.title, "学长服务");
  }
  assert.equal(pageIntent(undefined, "你会记住我吗？"), "memoryHelp");
  assert.equal(pageIntent(sceneFor("home/index"), "我的运营待办"), "today_actions");
  assert.equal(jobPath("__proto__"), "");
  assert.equal(pageIntent(sceneFor("learning/index"), "今天还有多少待办？"), "");
});
function mount(routeKey) {
  const app = { globalData: { personSessionToken: "sample" } };
  const calls = [], links = [];
  let options;
  global.getApp = () => app;
  global.wx = { getWindowInfo: () => ({windowWidth:375,windowHeight:720}), navigateTo: o => links.push(o.url) };
  global.Component = value => { options = value; };
  const api = require("../utils/request");
  api.request = (url, config) => {
    calls.push([url,config]);
    return Promise.resolve({ success: true, data: url.endsWith("/workbench") ? {
      summary:{pending_action_count:5,completed_action_count:3},
      entries:[{key:"today_actions",available:true},{key:"activities",available:false}]
    } : url.endsWith("/me") ? {member:{member_id:1,class_name:"示例班",phone:"private"}} : {} });
  };
  for (const mod of ["../components/xiaoshu/index","../utils/assistant-controller"]) delete require.cache[require.resolve(mod)];
  require("../components/xiaoshu/index");
  const view = { ...options.methods, data: {...options.data,routeKey}, setData(patch){Object.assign(this.data,patch);} };
  options.lifetimes.attached.call(view);
  return { app, view, calls, links, last:()=>view.data.messages.at(-1), hide:()=>options.pageLifetimes.hide.call(view) };
}
test("lazy mount, drag, minimize, same-page context, identity change and navigation", async () => {
  const {app,view,calls,last,hide} = mount("operations/renewal-watch");
  const touch = (clientX,clientY) => ({touches:[{clientX,clientY}]});
  view.startDrag(touch(330,500)); view.drag(touch(10,900)); view.expand();
  assert.equal(view.data.expanded,false);
  assert.ok(view.data.left && view.data.top < 640);
  assert.equal(calls.length,0);
  view.expand();
  await view.ask("接下来怎么办？");
  assert.match(last().text,/当月续费/);
  view.collapse(); view.expand();
  assert.equal(view.data.messages.length,1);
  await view.ask("我是谁？");
  assert.match(last().text,/示例班/);
  assert.doesNotMatch(last().text,/private/);
  assert.deepEqual(calls.map(r=>r[0]),["/api/v1/knowledge/public","/api/v1/wechat/me"]);
  app.assistantListeners.forEach(clear=>clear());
  assert.equal(view.data.messages.length,0);
  assert.equal(view.data.expanded,false);
  view.expand(); view.edit({detail:{value:"草稿"}}); hide();
  assert.equal(view.data.draft,"");
});
test("workbench summary is account bound, no unavailable destinations or delayed replies", async () => {
  const {view,calls,last,links,hide} = mount("operations/index");
  view.expand();
  await view.ask("今天还有多少待办？");
  assert.match(last().text,/5 项待处理/);
  assert.equal(calls.at(-1)[1].auth,true);
  view.open({currentTarget:{dataset:{id:last().id}}});
  assert.deepEqual(links,["/pages/operations/today-actions"]);
  await view.ask("打开活动管理");
  assert.equal(last().job,undefined);
  assert.match(last().text,/授权/);
  const pending=view.ask("今日行动");
  hide(); await pending;
  assert.equal(view.data.messages.length,0);
});
