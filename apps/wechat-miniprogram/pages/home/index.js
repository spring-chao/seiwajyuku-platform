const app = getApp();
const { request } = require("../../utils/request");
const { resolveVolunteerServices } = require("../../utils/volunteer-services");
const { identityChangePending, revokeCurrentBinding } = require("../../utils/identity-session");

const emptyPair = { pairOpen: false, pairBusy: false, pairMessage: "", pairSuccess: false };
const homeSession = () => app.globalData.personSessionToken || app.globalData.memberSessionToken || "";

function clearLocalSession() {
  if (typeof app.clearPersonSession === "function") {
    app.clearPersonSession();
    return;
  }
  // Keep the shipped member-only pages and their lightweight test harnesses
  // compatible while the app-level credential becomes person-scoped.
  if (typeof app.clearMemberSession === "function") {
    app.clearMemberSession();
    return;
  }
  if (app.globalData) {
    app.globalData.personSessionToken = "";
    app.globalData.memberSessionToken = "";
  }
}

Page({
  data: {
    loading: true,
    unbinding: false,
    accountSettingsOpen: false,
    ...emptyPair,
    member: null,
    identities: null,
    isEmployee: false,
    operationEntries: [],
    identityState: "checking",
    canManageStudyMeeting: false,
    isVolunteer: false,
    volunteerRoles: [],
    serviceMessage: "",
    displayRole: "",
    displayScope: "",
    errorMessage: "",
    bindingActionLabel: "绑定我的身份"
  },

  onLoad(options = {}) {
    this._manageIdentity = options.manage_identity === "1";
    // Existing homepage codes keep scene=home. Activity codes can also arrive
    // through a compatible homepage link without losing their activity token.
    if (options.token || options.event_id || /^ci_/.test(String(options.scene || ""))) {
      const { checkinTarget, checkinPath } = require("../../utils/checkin");
      const target = checkinTarget(options);
      if (target) wx.navigateTo({ url: checkinPath(target) });
    }
  },

  onShow() {
    this._homeVisible = true;
    this.loadHome();
  },

  onHide() {
    this._homeVisible = false;
    this._homeVisibilityEpoch = (this._homeVisibilityEpoch || 0) + 1;
    this._homeLoadVersion = (this._homeLoadVersion || 0) + 1;
    this.setData({ ...emptyPair, loading: false, unbinding: false, accountSettingsOpen: false, member: null, identities: null, isEmployee: false,
      operationEntries: [], identityState: "unknown", canManageStudyMeeting: false,
      isVolunteer: false, volunteerRoles: [], displayRole: "", displayScope: "", serviceMessage: "" });
  },

  onUnload() { this._unloaded = true; this._pairView = null; this.onHide(); },

  async loadHome(allowResume = true) {
    const version = this._homeLoadVersion = (this._homeLoadVersion || 0) + 1;
    let token = app.globalData.personSessionToken || app.globalData.memberSessionToken || "";
    const current = () => this._homeLoadVersion === version &&
      (app.globalData.personSessionToken || app.globalData.memberSessionToken || "") === token;
    this.setData({ loading: true, errorMessage: "", canManageStudyMeeting: false });
    const next = {
      member: null, identities: null, isEmployee: false, operationEntries: [], identityState: token ? "unknown" : "unbound",
      canManageStudyMeeting: false, isVolunteer: false, volunteerRoles: [],
      serviceMessage: "", displayRole: "", displayScope: "",
      bindingActionLabel: this.data.bindingActionLabel || "绑定我的身份"
    };
    if (!token && allowResume && typeof wx.login === "function") {
      try {
        const login = await new Promise((resolve, reject) => wx.login({ success: resolve, fail: reject }));
        if (!current()) return;
        if (login.code) {
          const resumed = await request("/api/v1/wechat/member-bindings/resume", {
            method: "POST", data: { wx_login_code: login.code }
          });
          if (!current()) return;
          if (resumed.data?.bound && resumed.data.session_token) {
            app.setPersonSession(resumed.data.session_token);
            return this.loadHome(false);
          }
        }
      } catch {
        if (!current()) return;
        this.setData({ loading: false, identityState: "unknown", errorMessage: "暂时无法恢复微信登录，请重试。" });
        return;
      }
    }
    if (token) {
      try {
        const me = await request("/api/v1/wechat/me", { auth: true });
        if (!current()) return;
        next.member = me.data && me.data.member;
        next.identities = me.data && me.data.identities;
        next.isEmployee = Boolean(next.identities && next.identities.operations && next.identities.operations.is_employee);
        if (!next.member && !next.isEmployee) throw new Error("当前没有可用的学长或工作人员身份，请联系工作人员。");
        next.identityState = "bound";
        this.setData({ member: next.member, identities: next.identities, identityState: "bound" });
        next.displayScope = next.member
          ? `${next.member.class_name || "暂未关联班级"} · ${next.member.study_group_name || "暂未关联小组"}`
          : "工作人员移动运营身份已确认";
        // Volunteer identity is resolved independently from study-meeting
        // context. The backend returns capabilities; technical role keys never
        // reach the UI and study-meeting pages still enforce their own checks.
        if (next.member) try {
          const servicesResponse = await request("/api/v1/wechat/volunteer-services", { auth: true });
          if (!current()) return;
          const serviceState = resolveVolunteerServices(servicesResponse.data);
          next.volunteerRoles = serviceState.roles;
          next.isVolunteer = serviceState.isVolunteer;
          next.canManageStudyMeeting = serviceState.canManageStudyMeeting;
          next.displayRole = [...new Set(serviceState.roles.map(item => item.position_name || "志工").filter(Boolean))].join("、");
          if (next.isVolunteer && !next.canManageStudyMeeting && !serviceState.canViewClassAttendance) {
            next.serviceMessage = "当前暂无需要操作的线上服务。";
          }
        } catch (error) {
          if (!current()) return;
          if (error.statusCode === 401) throw error;
          if (error.statusCode !== 403 && error.statusCode !== 404) {
            next.errorMessage = "志工服务暂时无法加载，请重试。";
          }
        }
        if (next.isEmployee) {
          try {
            const workbench = await request("/api/v1/wechat/operations/workbench", { auth: true });
            if (!current()) return;
            next.operationEntries = (workbench.data && workbench.data.entries) || [];
          } catch (error) {
            if (!current()) return;
            if (error.statusCode === 401) throw error;
          if (error.statusCode !== 403 && error.statusCode !== 404) {
              next.errorMessage = "工作人员入口暂时无法加载，请重试。";
            }
          }
        }
      } catch (error) {
        if (!current()) return;
        if (error.statusCode === 401) {
          clearLocalSession();
          token = "";
          if (allowResume) return this.loadHome();
          next.identityState = "unbound";
          next.member = null;
        } else {
          // A network/server error is NOT evidence of being an applicant.
          next.errorMessage = "暂时无法确认学员身份，请重试。";
        }
      }
    }
    if (!current()) return;
    if (!next.isEmployee || this._pairView?.session !== token) this._pairView = null;
    this.setData({ ...emptyPair, ...next, loading: false });
    if (this._pairView) this.showPairState(this._pairView);
    // A staff-only person should land directly on the operational workbench.
    // A member/volunteer/staff composite keeps the combined entry page so the
    // person session can expose each identity without merging permissions.
    const isStaffOnly = next.isEmployee && !next.member && !next.isVolunteer && next.operationEntries.length;
    if (isStaffOnly && !this._pairView && !this._manageIdentity && !this._staffOnlyRedirected) {
      this._staffOnlyRedirected = true;
      wx.redirectTo({ url: "/pages/operations/index" });
    } else if (!isStaffOnly) {
      this._staffOnlyRedirected = false;
    }
  },

  openBinding() {
    if (this.data.unbinding || identityChangePending()) return;
    wx.navigateTo({ url: "/pages/identity/bind" });
  },

  openTodayCheckin() {
    wx.navigateTo({ url: "/pages/checkin/events" });
  },

  openAssistant() {
    wx.navigateTo({ url: "/pages/assistant/index" });
  },

  // Keep only the result in page memory. The native form owns the code until submit.
  showPairState(view, patch = {}) {
    if (!view || this._pairView !== view || this._unloaded) return;
    if (view.session !== homeSession()) {
      this._pairView = null;
      if (this._homeVisible) this.setData({ ...emptyPair, pairMessage: "登录身份已变化，请重新打开绑定。" });
      return;
    }
    Object.assign(view, patch);
    if (this._homeVisible && this.data.isEmployee && !this.data.loading) {
      this.setData({ accountSettingsOpen: true, pairOpen: view.open, pairBusy: view.busy,
        pairMessage: view.message, pairSuccess: view.success });
    }
  },

  pairWeCom(event) {
    if (!this.data.isEmployee || !this._homeVisible || this.data.loading || this.data.unbinding ||
        identityChangePending() || this._pairView?.busy) return;
    const action = event.currentTarget.dataset.action;
    if (!["bind", "unlink"].includes(action)) return;
    const session = homeSession();
    if (!session) {
      this.setData({ ...emptyPair, pairMessage: "登录已失效，请重新进入小程序。" });
      return;
    }
    const view = this._pairView = { session, open: action === "bind", busy: false, message: "", success: false };
    this.showPairState(view);
    if (view.open) return;
    const epoch = this._homeVisibilityEpoch;
    wx.showModal({
      title: "解除企微助手绑定",
      content: "解除后将无法在企微中办理业务或查询学长电话，普通问答仍可使用。",
      confirmText: "解除",
      success: res => {
        if (res.confirm && epoch === this._homeVisibilityEpoch) this.savePair(view, { action: "unlink" });
      },
      fail: () => this.showPairState(view, { message: "未能打开确认窗口，未解除绑定。" })
    });
  },

  cancelPair() {
    if (this._pairView?.busy) return;
    this._pairView = null;
    this.setData({ ...emptyPair });
  },

  submitPair(event) {
    const view = this._pairView;
    if (!view?.open || view.busy) return;
    const code = String(event.detail?.value?.code || "").trim().toUpperCase();
    if (!/^[A-Z2-9]{12}$/.test(code)) {
      this.showPairState(view, { message: "请输入完整的 12 位配对码，仅含英文字母和数字 2 至 9。" });
      return;
    }
    return this.savePair(view, { action: "bind", code });
  },

  async savePair(view, data) {
    if (this._pairView !== view || view.busy || !this._homeVisible || !this.data.isEmployee ||
        this.data.loading || this.data.unbinding || identityChangePending()) return;
    const bind = data.action === "bind";
    this.showPairState(view, { busy: true, message: bind ? "正在核验配对码…" : "正在解除绑定…" });
    if (this._pairView !== view) return;
    try {
      const response = await request("/api/v1/wecom/staff/binding", { method: "POST", auth: true,
        header: { "content-type": "application/json" }, data });
      if (!response?.success || response.data?.bound !== bind) throw new Error();
      this.showPairState(view, { busy: false, open: false, success: true,
        message: bind ? "已绑定企微助手。请回到原私聊发送「测试通知」，应收到「小塾通知测试」。" : "已解除企微助手绑定。" });
    } catch (e) {
      const reason = {
        401: "微信登录已失效，请重新进入小程序后再试。",
        403: "未能确认在岗专职身份，请核对「我的入口」是否显示工作人员。",
        409: e.message?.includes("已有绑定") ? "此账号已有企微绑定。请先在原私聊问「绑定成功了吗」，确认后再决定是否更换。" :
          "配对码无效或已过期。请在本人企微私聊发「配对码」，使用最新的码。",
        422: "配对码格式有误，请核对后重新提交。"
      }[e.statusCode];
      this.showPairState(view, { busy: false, message: reason ||
        "未能确认操作结果，请在企微私聊问「绑定成功了吗」，再决定是否重试。" });
    }
  },

  toggleAccountSettings() {
    if (this.data.unbinding || this._pairView?.busy) return;
    if (this.data.accountSettingsOpen) this.cancelPair();
    this.setData({ accountSettingsOpen: !this.data.accountSettingsOpen });
  },

  openGoals() {
    const panel = this.selectComponent("#goalPanel");
    if (panel && this.data.member) panel.openList();
  },

  openLearning() {
    if (this.data.identityState !== "bound") return;
    wx.navigateTo({ url: "/pages/learning/index" });
  },

  openProfile() {
    if (this.data.identityState !== "bound") return;
    wx.navigateTo({ url: "/pages/profile/index" });
  },

  openServices() {
    if (this.data.identityState !== "bound" || !this.data.isVolunteer) return;
    wx.navigateTo({ url: "/pages/services/index" });
  },

  openStudyMeeting() {
    if (this.data.loading || !this.data.member || !this.data.canManageStudyMeeting) return;
    wx.navigateTo({ url: "/pages/study-meeting/index" });
  },

  openOperations() {
    if (!this.data.isEmployee) return;
    wx.navigateTo({ url: "/pages/operations/index" });
  },

  unbind() {
    if (this._pairView?.busy || this.data.unbinding || identityChangePending()) return;
    const token = app.globalData.personSessionToken || app.globalData.memberSessionToken || "";
    const epoch = this._homeVisibilityEpoch || 0;
    const current = () => this._homeVisible !== false && (this._homeVisibilityEpoch || 0) === epoch &&
      (app.globalData.personSessionToken || app.globalData.memberSessionToken || "") === token;
    this.setData({ unbinding: true });
    wx.showModal({
      title: "解除当前微信绑定？",
      content: "解除后可重新绑定其他人员，平台人员资料不会删除。",
      success: async result => {
        try {
          if (!result.confirm || !current()) return;
          if (!await revokeCurrentBinding(current)) return;
          this._homeLoadVersion = (this._homeLoadVersion || 0) + 1;
          if (this._homeVisible === false) return;
          this.setData({ member: null, identityState: "unbound", canManageStudyMeeting: false,
            isVolunteer: false, volunteerRoles: [], displayRole: "", displayScope: "", serviceMessage: "",
            bindingActionLabel: "重新绑定我的身份", isEmployee: false, operationEntries: [], identities: null });
          wx.showToast({ title: "已解除绑定", icon: "success" });
          await this.loadHome();
        } catch (error) {
          if (current()) wx.showToast({ title: error.message || "解除失败", icon: "none" });
        } finally {
          if (this._homeVisible !== false) this.setData({ unbinding: false });
        }
      },
      fail: () => { if (current()) this.setData({ unbinding: false }); }
    });
  }
});
