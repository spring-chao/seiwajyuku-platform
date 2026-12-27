const { request } = require("./request");
const { classify, enrollmentReply } = require("./assistant-dialog");
const { beginPrivateRequest, sessionToken, showPrivatePage, hidePrivatePage } = require("./page-session");
const { topics, links, safe, intentOf, resolveAnswer, reply, publicGuide } = require("./member-assistant");

const { pageIntent, pageAnswer, jobPath } = require("./assistant-scene");

const empty = () => ({
  draft: "", messages: [], busy: false, anchor: "", follow: [], selected: 0,
  questions: topics[0].questions
});

module.exports = {
  data: { ...empty(), topics },

  onLoad() {
    this.setData({ downloads: true });
    request("/api/v1/knowledge/public", { timeout: 5000 }).then(res => {
      if (res.success === true) {
        this._guide = publicGuide(res.data);
        const terms = res.data.terms;
        if (Array.isArray(terms) && terms.every(t => typeof t === "string" && t.length >= 2)) this._terms = terms;
      }
    }).catch(() => { /* The bundled public guide remains available offline. */ });
  },

  feedback() {
    if (!this._token || this._sending || !this._privateVisible) return;
    const current = beginPrivateRequest(this, "feedback");
    if (this._token !== sessionToken()) return this.reset();
    wx.showModal({
      title: "向运营人员反馈问题", editable: true, confirmText: "提交",
      placeholderText: "另写通用问题，请勿包含姓名、联系方式等个人资料",
      success: async res => {
        if (!current() || !res.confirm || this._sending) return;
        const question = (res.content || "").trim();
        if (question.length < 4 || question.length > 100 || intentOf(question) === "sensitive") {
          return wx.showToast({ title: "请填写 4 到 100 字的通用问题，不含敏感信息", icon: "none" });
        }
        this._sending = true;
        try {
          const receipt = await request("/api/v1/knowledge/feedback/member", { method: "POST", auth: true, data: { question } });
          if (!receipt || receipt.success !== true) throw new Error("unconfirmed");
          if (current()) wx.showToast({ title: "已反馈，谢谢", icon: "none" });
        } catch (err) {
          if (current()) wx.showToast({ title: err.statusCode === 422 ? "请去除个人信息或特殊格式" : "反馈未提交，请核对登录或稍后重试", icon: "none" });
        } finally { this._sending = false; }
      }
    });
  },

  onShow() {
    this.removePreview();
    showPrivatePage(this);
    this._token = sessionToken();
  },

  onHide() {
    this._enrollment = null;
    this._filters = null;
    this._more = null;
    this._lastIntent = "";
    this._token = "";
    hidePrivatePage(this, empty());
  },

  onUnload() { this.onHide(); this.removePreview(); },

  removePreview() {
    if (this._preview) {
      wx.getFileSystemManager().unlink({filePath: this._preview, fail() {}});
      this._preview = "";
    }
  },

  nextFiles(event) {
    if (!this._token || this._token !== sessionToken() || !this._privateVisible) return this.reset();
    const item = this.data.messages.find(r => r.id === Number(event.currentTarget.dataset.id));
    if (!item || !this._more || !this._more[item.id]) return;
    const rest = this._more[item.id];
    item.files = item.files.concat(rest.splice(0,5));
    item.more = rest.length > 0;
    this.setData({messages: this.data.messages});
  },

  async download(event) {
    if (!this._token || this._token !== sessionToken() || !this._privateVisible || this._opening) return;
    const { id, file } = event.currentTarget.dataset;
    const message = this.data.messages.find(r => r.id === Number(id));
    const item = message && message.files && message.files.find(r => r.id === file);
    if (!item) return;
    const current = beginPrivateRequest(this, "download");
    this._opening = true;
    this.removePreview();
    wx.showLoading({ title: "下载中", mask: true });
    try {
      const res = await request("/api/v1/knowledge/materials/" + item.id, {auth: true, timeout: 30000});
      if (!current()) return;
      const fs = wx.getFileSystemManager();
      const filePath = wx.env.USER_DATA_PATH + "/study-" + item.id + "." + item.ext;
      await new Promise((success, fail) => fs.writeFile({filePath, data: res.data.base64, encoding: "base64", success, fail}));
      if (!current()) return fs.unlink({filePath, fail() {}});
      this._preview = filePath;
      wx.openDocument({filePath, fileType: item.ext, showMenu: true,
        fail: () => {
          this.removePreview();
          if (current()) wx.showToast({title: "无法打开文件，请联系运营人员核对", icon: "none"});
        }});
    } catch (err) {
      if (current()) wx.showToast({title: err.statusCode === 404 ? "资料已下架，请重新查询" :
        err.statusCode === 401 ? "请重新绑定学长身份" : "下载失败，请稍后重试", icon: "none"});
    } finally {
      wx.hideLoading();
      this._opening = false;
    }
  },

  reset() {
    this.onHide();
    this.onShow();
  },

  changeTopic(event) {
    const selected = Number(event.currentTarget.dataset.index);
    if (Number.isInteger(selected) && topics[selected]) {
      this.setData({ selected, questions: topics[selected].questions });
    }
  },

  edit(event) { this.setData({ draft: event.detail.value }); },

  send(event) {
    const value = event && event.detail && event.detail.value;
    return this.ask(typeof value === "string" ? value : this.data.draft);
  },

  choose(event) { return this.ask(event.currentTarget.dataset.question); },

  async ask(input) {
    if (this.data.busy || this._privateVisible !== true) return;
    if (this._token !== sessionToken()) {
      this.reset();
      wx.showToast({ title: "身份已切换，请重新提问", icon: "none" });
      return;
    }
    const question = String(input || "").trim().slice(0, 120);
    if (!question) return;
    const current = beginPrivateRequest(this, "question");
    const guide = this._guide;
    let intent = intentOf(question, this._lastIntent, guide);
    const local = ["sensitive","private"].includes(intent) ? "" : pageIntent(this.data.scene, question);
    const id = this._serial = (this._serial || 0) + 1;
    const messages = this.data.messages.slice(-14);
    messages.push({ id, question: intent === "sensitive" ? "已隐藏含敏感信息的问题" : safe(question) });
    this.setData({ messages, anchor: "msg" + id, busy: true, draft: "", follow: [] });
    const get = async (path, auth) => {
      if (!current()) throw new Error("stale");
      const response = await request(path, { auth });
      if (!current() || !response || response.success === false || !response.data) throw new Error("unavailable");
      return response.data;
    };
    let result;
    try {
      if (local) {
        intent = local;
        result = await pageAnswer(this.data.scene, intent, get, Boolean(this._token));
      } else {
        intent = await classify({ question, local: intent, last: this._lastIntent, guide,
          terms: this._terms, signedIn: Boolean(this._token), request, options: this._enrollment?.options, current });
        if (!current()) return;
        result = ["price", "applyCode"].includes(intent)
          ? await enrollmentReply(question, intent, this._enrollment?.target, get)
          : await resolveAnswer(intent, question, get, Boolean(this._token), guide, this._filters);
      }
      if (!current()) return;
      this._enrollment = result.context;
      delete result.context;
      this._filters = result.filters;
      delete result.filters;
      if (result.remaining) {
        if (!this._more) this._more = {};
        this._more[id] = result.remaining;
        delete result.remaining;
      }
      if (this._more) for (const key of Object.keys(this._more)) {
        if (!messages.some(r => r.id === Number(key))) delete this._more[key];
      }
      if (guide && this._token && (intent === "unknown" || result.text.startsWith("暂未找到相关指南"))) result.feedback = true;
      if (!current()) return;
      this._lastIntent = intent;
    } catch (error) {
      if (!current()) return;
      if (error.statusCode === 401) {
        const app = getApp();
        if (typeof app.clearPersonSession === "function") app.clearPersonSession();
        else app.clearMemberSession();
        this.reset();
        this.setData({
          messages: [{ id, ...reply("登录已失效，请重新绑定后查询自己的记录。", "bind") }]
        });
        return;
      }
      this._lastIntent = "";
      this._filters = null;
      this._enrollment = null;
      result = ["price", "applyCode"].includes(intent) ? reply("暂时无法核实入塾信息，请稍后重试或向拟加入的塾核实。")
        : intent === "materials" ? reply("资料目录暂时无法加载，请稍后再试。") : intent === "events"
        ? reply("当前场次暂时无法加载。现场可用微信扫描备用签到码，或请工作人员帮助签到。", "checkin")
        : reply("暂时无法核实您的记录，请稍后再试。", "home");
    }
    if (!current()) return;
    messages[messages.length - 1] = { ...messages[messages.length - 1], ...result };
    this.setData({ messages, anchor: (intent === "directory" || result.files ? "msg" : "end") + id, follow: result.follow, busy: false });
  },

  async apply(event) {
    const item = this.data.messages.find(r => r.id === Number(event.currentTarget.dataset.id));
    if (!this._privateVisible || !item?.apply || this._token !== sessionToken() || this._applying) return;
    const current = beginPrivateRequest(this, "enrollment");
    this._applying = true;
    try {
      const res = await request("/api/v1/public/portal", { auth: false });
      if (!current()) return;
      const token = res.data?.enrollment_entry?.handoff_token;
      if (!res.success || !res.data.enrollment_available || !token) throw new Error("inactive");
      const target = item.target ? "&target=" + encodeURIComponent(item.target) : "";
      wx.navigateTo({ url: "/pages/enrollment/index?token=" + encodeURIComponent(token) + target,
        fail: () => wx.showToast({ title: "申请表打开失败，请稍后再试", icon: "none" }) });
    } catch (_) {
      if (current()) wx.showToast({ title: "申请入口暂不可用，请稍后再试", icon: "none" });
    } finally { this._applying = false; }
  },

  open(event) {
    if (this._privateVisible !== true || this.data.busy) return;
    if (sessionToken() !== this._token) return this.reset();
    const message = this.data.messages.find(item => item.id === Number(event.currentTarget.dataset.id));
    const job = jobPath(message?.job);
    if (job && this.data.scene) return this.visit(job);
    if (!message || !Object.prototype.hasOwnProperty.call(links, message.link)) return;
    const year = ["history", "activity"].includes(message.link) && /^(19|20)\d{2}$/.test(String(message.year))
      ? "&year=" + message.year : "";
    const url = links[message.link][1] + year;
    if (this.data.scene) return this.visit(url);
    if (message.link === "home") wx.reLaunch({ url });
    else wx.navigateTo({ url, fail: () => wx.showToast({ title: "请返回首页后再试", icon: "none" }) });
  }
};
