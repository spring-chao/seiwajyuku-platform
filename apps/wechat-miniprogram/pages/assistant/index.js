const { request } = require("../../utils/request");
const { beginPrivateRequest, sessionToken, showPrivatePage, hidePrivatePage } = require("../../utils/page-session");
const { topics, links, safe, intentOf, resolveAnswer, reply, publicGuide } = require("../../utils/member-assistant");

const empty = () => ({
  draft: "", messages: [], busy: false, anchor: "", follow: [], selected: 0,
  questions: topics[0].questions
});

Page({
  data: { ...empty(), topics },

  onLoad() {
    if (getApp().globalData.environment === "PRODUCTION") return;
    request("/api/v1/knowledge/public", { timeout: 5000 }).then(res => {
      if (res.success === true) this._guide = publicGuide(res.data);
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
    showPrivatePage(this);
    this._token = sessionToken();
  },

  onHide() {
    this._lastIntent = "";
    this._token = "";
    hidePrivatePage(this, empty());
  },

  onUnload() { this.onHide(); },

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
    const intent = intentOf(question, this._lastIntent, guide);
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
      result = await resolveAnswer(intent, question, get, Boolean(this._token), guide);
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
      result = intent === "events"
        ? reply("当前场次暂时无法加载。现场可用微信扫描备用签到码，或请工作人员帮助签到。", "checkin")
        : reply("暂时无法核实您的记录，请稍后再试。", "home");
    }
    if (!current()) return;
    messages[messages.length - 1] = { ...messages[messages.length - 1], ...result };
    this.setData({ messages, anchor: (intent === "directory" ? "msg" : "end") + id, follow: result.follow, busy: false });
  },

  open(event) {
    if (this._privateVisible !== true || this.data.busy) return;
    if (sessionToken() !== this._token) return this.reset();
    const message = this.data.messages.find(item => item.id === Number(event.currentTarget.dataset.id));
    if (!message || !Object.prototype.hasOwnProperty.call(links, message.link)) return;
    const year = ["history", "activity"].includes(message.link) && /^(19|20)\d{2}$/.test(String(message.year))
      ? "&year=" + message.year : "";
    const url = links[message.link][1] + year;
    if (message.link === "home") wx.reLaunch({ url });
    else wx.navigateTo({ url, fail: () => wx.showToast({ title: "请返回首页后再试", icon: "none" }) });
  }
});
