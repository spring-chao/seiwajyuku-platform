const app = getApp();
const { enrollmentRulesDocument } = require("../../utils/enrollment-rules");

const REQUIRED_FIELDS = [
  ["name", "姓名"],
  ["target_shuku_org_unit_id", "申请加入的塾"],
  ["phone", "手机号"],
  ["birthday", "出生日期"],
  ["gender", "性别"],
  ["political_status", "政治面貌"],
  ["referrer", "推荐人"],
  ["company_name", "公司名称"],
  ["company_address", "公司地址"],
  ["position", "职务"],
  ["invoice_type", "发票类型"],
  ["industry_category", "所属行业"],
  ["employee_count", "员工人数"],
  ["company_products", "主要产品或服务"],
  ["annual_sales", "年销售额（万）"],
  ["profit_margin", "利润率"],
  ["goal_years", "计划学习年限"],
  ["revenue_growth_target", "业绩提升目标"],
  ["profit_growth_target", "利润提升目标"]
];

const INDUSTRY_OPTIONS = [
  "制造业",
  "纺织 / 服装",
  "商贸 / 零售",
  "服务业",
  "建筑 / 工程",
  "信息技术 / 软件",
  "餐饮 / 文旅",
  "医疗 / 健康",
  "教育",
  "金融 / 投资",
  "房地产",
  "其他"
];
const GENDER_OPTIONS = ["男", "女"];
const GENDER_VALUES = ["MALE", "FEMALE"];
const POLITICAL_OPTIONS = ["群众", "党员"];
const POSITION_OPTIONS = [
  "法人代表",
  "董事长",
  "合伙人",
  "股东",
  "总经理",
  "经营者夫妻",
  "经营者二代"
];
const INVOICE_OPTIONS = ["普票", "专票", "无需开票"];
const INVOICE_VALUES = ["NORMAL", "SPECIAL", "NONE"];
const PROFIT_OPTIONS = ["10%及以上", "0%～10%以下", "亏损"];
const PROFIT_VALUES = ["GE_10_PERCENT", "LT_10_PERCENT", "LOSS"];
const GROWTH_OPTIONS = ["1.5倍", "2倍", "3倍", "5倍", "自定义"];
const GROWTH_VALUES = ["1.5", "2", "3", "5", "CUSTOM"];
const GOAL_YEAR_OPTIONS = ["1年", "2年", "3年", "5年", "自定义"];
const GOAL_YEAR_VALUES = ["1", "2", "3", "5", "OTHER"];

function decodeScene(value) {
  if (!value) return "";
  try {
    return decodeURIComponent(value);
  } catch (error) {
    return value;
  }
}

function cleanPayload(payload) {
  Object.keys(payload).forEach(field => {
    if (payload[field] === "" || payload[field] === undefined) delete payload[field];
  });
  return payload;
}

function todayLabel() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

function validBirthday(value, maximum) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value < "1900-01-01" || value > maximum) return false;
  const [year, month, day] = value.split("-").map(Number);
  const parsed = new Date(Date.UTC(year, month - 1, day));
  return parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1 && parsed.getUTCDate() === day;
}

Page({
  data: {
    config: app.globalData,
    birthdayMax: todayLabel(),
    token: "",
    state: "loading",
    errorMessage: "",
    submitting: false,
    submitted: false,
    formMeta: {
      title: "新学长信息登记",
      subtitle: "欢迎您填写入塾申请资料",
      notice: "提交资料不代表已经正式入塾。工作人员审核资料、确认所属分中心及会费后，才会建立正式学员档案。",
      privacy_notice: "所填资料仅用于入塾审核与后续服务。手机号、税号和企业财务资料将按权限使用。",
      target_shuku_options: [],
      business_config_status: "TARGET_SHUKU_REQUIRED",
      business_config_code: "BUSINESS_CONFIG_REQUIRED",
      joining_notice: null,
      payment_instructions: null,
      payment: null,
      contact: null,
      fee_amount: null,
      fee_unit: null,
      fee_applies_to: [],
      service_address: null,
      contacts: null,
      joining_rules: []
    },
    purposeItems: [
      {
        title: "建立学员档案与开通账号",
        description: "用于建立您的学员档案，并开通后续学习所需的学员账号。"
      },
      {
        title: "更快协助办理入塾",
        description: "便于工作人员及时联系您，更快完成入塾审核与办理。"
      },
      {
        title: "提供后续学习服务",
        description: "为后续课程、活动及学习服务提供准确的基础信息。"
      }
    ],
    industryOptions: INDUSTRY_OPTIONS,
    politicalOptions: POLITICAL_OPTIONS,
    positionOptions: POSITION_OPTIONS,
    invoiceOptions: INVOICE_OPTIONS,
    genderOptions: GENDER_OPTIONS,
    profitOptions: PROFIT_OPTIONS,
    growthOptions: GROWTH_OPTIONS,
    goalYearOptions: GOAL_YEAR_OPTIONS,
    targetShukuOptions: [],
    selectedTargetShukuId: "",
    selectedTargetShukuName: "",
    targetShukuLocked: false,
    brandRegionName: "",
    form: {
      name: "",
      target_shuku_org_unit_id: "",
      phone: "",
      birthday: "",
      gender: "",
      political_status: "",
      social_role: "",
      referrer: "",
      email: "",
      company_name: "",
      company_address: "",
      position: "",
      invoice_type: "",
      invoice_title: "",
      invoice_tax_id: "",
      industry_category: "",
      industry_other: "",
      employee_count: "",
      company_products: "",
      annual_sales: "",
      profit_margin: "",
      goal_years: "",
      goal_years_other: "",
      revenue_growth_target: "",
      revenue_growth_other: "",
      profit_growth_target: "",
      profit_growth_other: "",
      notes: ""
    },
    isIndustryOther: false,
    isInvoiceDetailsVisible: false,
    isGoalYearsOther: false,
    isRevenueCustom: false,
    isProfitCustom: false,
    rulesAcknowledged: false,
    privacyConsent: false,
    joiningDocument: null
  },

  onLoad(options) {
    this.setData({ birthdayMax: todayLabel() });
    const token = decodeScene((options && (options.scene || options.token)) || "");
    this.setData({ token });
    if (!token) {
      this.setData({ state: "error", errorMessage: "请使用工作人员提供的有效小程序码进入。" });
      return;
    }
    this.loadForm(options && options.target ? decodeScene(options.target) : "");
  },

  request(path, options) {
    const baseUrl = (this.data.config.apiBaseUrl || "").replace(/\/$/, "");
    return new Promise((resolve, reject) => {
      wx.request({
        url: `${baseUrl}${path}`,
        timeout: 20000,
        ...options,
        success: response => {
          if (response.statusCode >= 200 && response.statusCode < 300) {
            resolve(response.data);
            return;
          }
          reject(new Error(this.errorFromResponse(response.data)));
        },
        fail: error => reject(new Error(error.errMsg || "网络请求失败"))
      });
    });
  },

  errorFromResponse(data) {
    if (!data) return "服务暂时不可用，请稍后重试。";
    if (typeof data.detail === "string") return data.detail;
    if (data.detail && typeof data.detail.message === "string") return data.detail.message;
    return "服务暂时不可用，请稍后重试。";
  },

  async loadForm(requestedTargetId = "") {
    this.setData({ state: "loading" });
    try {
      const query = requestedTargetId
        ? `?target_shuku_org_unit_id=${encodeURIComponent(requestedTargetId)}`
        : "";
      const response = await this.request(`/api/v1/public/enrollment/${encodeURIComponent(this.data.token)}${query}`, { method: "GET" });
      const metadata = response.data || {};
      const selectedTargetId = metadata.target_shuku_org_unit_id || "";
      const targetOptions = (metadata.target_shuku_options || []).map(item => ({
        id: item.id,
        unitCode: item.unit_code,
        name: item.name
      }));
      const selectedTarget = targetOptions.find(item => item.id === selectedTargetId);
      const selectedTargetName = metadata.target_shuku_name || (selectedTarget && selectedTarget.name) || "";
      const joiningRules = Array.isArray(metadata.joining_rules)
        ? metadata.joining_rules
        : (metadata.joining_notice ? [metadata.joining_notice] : []);
      this.setData({
        state: !metadata.target_shuku_locked && !selectedTargetId ? "selecting" : "ready",
        formMeta: { ...this.data.formMeta, ...metadata, joining_rules: joiningRules, joining_rules_document: metadata.joining_rules_document || null },
        joiningDocument: enrollmentRulesDocument({ ...metadata, joining_rules: joiningRules }),
        targetShukuOptions: targetOptions,
        selectedTargetShukuId: selectedTargetId,
        selectedTargetShukuName: selectedTargetName,
        brandRegionName: metadata.brand_region_name || selectedTargetName.replace(/塾$/, ""),
        targetShukuLocked: Boolean(metadata.target_shuku_locked),
        "form.target_shuku_org_unit_id": selectedTargetId,
        industryOptions: metadata.industry_options || INDUSTRY_OPTIONS,
        politicalOptions: metadata.political_status_options || POLITICAL_OPTIONS,
        positionOptions: metadata.position_options || POSITION_OPTIONS,
        invoiceOptions: metadata.invoice_types ? metadata.invoice_types.map(item => item.label) : INVOICE_OPTIONS,
        profitOptions: metadata.profit_margin_options ? metadata.profit_margin_options.map(item => item.label) : PROFIT_OPTIONS,
        growthOptions: metadata.growth_target_options
          ? [...metadata.growth_target_options.filter(item => item.value !== "UNSET").map(item => item.label), "自定义"]
          : GROWTH_OPTIONS,
        goalYearOptions: metadata.goal_year_options ? metadata.goal_year_options.map(item => item === "OTHER" ? "自定义" : `${item}年`) : GOAL_YEAR_OPTIONS
      });
    } catch (error) {
      this.setData({ state: "error", errorMessage: error.message || "申请入口加载失败，请联系工作人员。" });
    }
  },

  handleInput(event) {
    const field = event.currentTarget.dataset.field;
    this.setData({ [`form.${field}`]: event.detail.value });
  },

  handleTargetShukuSelect(event) {
    if (this.data.targetShukuLocked) return;
    const { id, name } = (event && event.currentTarget && event.currentTarget.dataset) || {};
    if (!id) return;
    this.setData({
      "form.target_shuku_org_unit_id": id,
      selectedTargetShukuId: id,
      selectedTargetShukuName: name || ""
    });
  },

  async continueToForm() {
    const targetId = this.data.selectedTargetShukuId || this.data.form.target_shuku_org_unit_id;
    if (!targetId) {
      wx.showToast({ title: "请先选择准备加入的塾", icon: "none" });
      return;
    }
    await this.loadForm(targetId);
  },

  changeTargetShuku() {
    if (this.data.targetShukuLocked) return;
    // The section-05 content changes with the target shuku, so a prior
    // acknowledgement must not silently carry over to a new profile.
    this.setData({ state: "selecting", rulesAcknowledged: false });
  },

  handleBirthdayChange(event) {
    this.setData({ "form.birthday": event.detail.value });
  },

  handleGenderChange(event) {
    this.setData({ "form.gender": GENDER_VALUES[Number(event.detail.value)] || "" });
  },

  handlePositionChange(event) {
    this.setData({ "form.position": this.data.positionOptions[Number(event.detail.value)] || "" });
  },

  handlePoliticalStatusChange(event) {
    const value = this.data.politicalOptions[Number(event.detail.value)] || "";
    this.setData({
      "form.political_status": value,
      "form.social_role": value === "党员" ? this.data.form.social_role : ""
    });
  },

  handleIndustryChange(event) {
    const value = this.data.industryOptions[Number(event.detail.value)] || "";
    this.setData({ "form.industry_category": value, isIndustryOther: value === "其他" });
  },

  handleInvoiceChange(event) {
    const value = INVOICE_VALUES[Number(event.detail.value)] || "";
    this.setData({
      "form.invoice_type": value,
      isInvoiceDetailsVisible: value !== "NONE"
    });
  },

  handleProfitChange(event) {
    this.setData({ "form.profit_margin": PROFIT_VALUES[Number(event.detail.value)] || "" });
  },

  handleGoalYearsChange(event) {
    const value = GOAL_YEAR_VALUES[Number(event.detail.value)] || "";
    this.setData({ "form.goal_years": value, isGoalYearsOther: value === "OTHER" });
  },

  handleRevenueGrowthChange(event) {
    const value = GROWTH_VALUES[Number(event.detail.value)] || "";
    this.setData({ "form.revenue_growth_target": value, isRevenueCustom: value === "CUSTOM" });
  },

  handleProfitGrowthChange(event) {
    const value = GROWTH_VALUES[Number(event.detail.value)] || "";
    this.setData({ "form.profit_growth_target": value, isProfitCustom: value === "CUSTOM" });
  },

  toggleRules() {
    this.setData({ rulesAcknowledged: !this.data.rulesAcknowledged });
  },

  openJoiningRules() {
    if (this.data.submitting || this.data.state !== "ready" || !this.data.joiningDocument) return;
    const document = this.data.joiningDocument;
    wx.navigateTo({
      url: "/pages/enrollment/rules",
      success: result => result.eventChannel.emit("joiningRules", document),
      fail: () => wx.showToast({ title: "守则详情打开失败，请重试", icon: "none" })
    });
  },

  togglePrivacy() {
    this.setData({ privacyConsent: !this.data.privacyConsent });
  },

  copyContactPhone(event) {
    const document = this.data.joiningDocument;
    if (this.data.state !== "ready" || !document || !document.businessReady) return;
    const contact = document.contacts[Number(event.currentTarget.dataset.index)];
    if (!contact || !contact.phone) return;
    wx.setClipboardData({
      data: contact.phone,
      success: () => wx.showToast({ title: "联系电话已复制", icon: "success" }),
      fail: () => wx.showToast({ title: "复制失败，请重试", icon: "none" })
    });
  },

  openPrivacyContract() {
    if (typeof wx.openPrivacyContract === "function") {
      wx.openPrivacyContract({ fail: () => this.showPrivacyFallback() });
      return;
    }
    this.showPrivacyFallback();
  },

  showPrivacyFallback() {
    wx.showModal({
      title: this.data.config.privacyContractTitle,
      content: this.data.formMeta.privacy_notice,
      showCancel: false,
      confirmText: "我已了解"
    });
  },

  validate() {
    const form = this.data.form;
    for (const [field, label] of REQUIRED_FIELDS) {
      if (String(form[field] || "").trim() === "") {
        wx.showToast({ title: `请填写${label}`, icon: "none" });
        return false;
      }
    }
    if (!/^1\d{10}$/.test(String(form.phone).trim())) {
      wx.showToast({ title: "请输入正确的11位手机号", icon: "none" });
      return false;
    }
    if (!validBirthday(form.birthday, todayLabel())) {
      wx.showToast({ title: "请选择有效且不晚于今天的出生日期", icon: "none" });
      return false;
    }
    if (!/^\d+$/.test(String(form.employee_count).trim())) {
      wx.showToast({ title: "员工人数请输入数字", icon: "none" });
      return false;
    }
    if (form.industry_category === "其他" && !form.industry_other.trim()) {
      wx.showToast({ title: "请填写其他行业", icon: "none" });
      return false;
    }
    if (form.invoice_type !== "NONE") {
      if (!form.invoice_title.trim() || !form.invoice_tax_id.trim()) {
        wx.showToast({ title: "请填写发票抬头和税号", icon: "none" });
        return false;
      }
    }
    if (this.data.isGoalYearsOther && !/^\d+$/.test(form.goal_years_other.trim())) {
      wx.showToast({ title: "请输入计划学习年限", icon: "none" });
      return false;
    }
    if ((this.data.isRevenueCustom && !/^\d+(\.\d+)?$/.test(form.revenue_growth_other.trim())) || (this.data.isProfitCustom && !/^\d+(\.\d+)?$/.test(form.profit_growth_other.trim()))) {
      wx.showToast({ title: "自定义目标请输入数字", icon: "none" });
      return false;
    }
    if (!this.data.rulesAcknowledged) {
      wx.showToast({ title: "请先阅读并确认加入守则", icon: "none" });
      return false;
    }
    if (!this.data.privacyConsent) {
      wx.showToast({ title: "请先同意隐私保护指引", icon: "none" });
      return false;
    }
    return true;
  },

  async submit() {
    if (this.data.submitting || !this.validate()) return;
    const form = this.data.form;
    const revenueTarget = this.data.isRevenueCustom ? form.revenue_growth_other.trim() : form.revenue_growth_target;
    const profitTarget = this.data.isProfitCustom ? form.profit_growth_other.trim() : form.profit_growth_target;
    const goalYears = this.data.isGoalYearsOther ? form.goal_years_other.trim() : form.goal_years;
    const payload = cleanPayload({
      name: form.name.trim(),
      target_shuku_org_unit_id: form.target_shuku_org_unit_id,
      phone: form.phone.trim(),
      privacy_consent: true,
      rules_acknowledged: true,
      gender: form.gender,
      birthday: form.birthday,
      political_status: form.political_status.trim(),
      social_role: form.social_role.trim(),
      referrer: form.referrer.trim(),
      email: form.email.trim(),
      company_name: form.company_name.trim(),
      company_address: form.company_address.trim(),
      position: form.position.trim(),
      invoice_type: form.invoice_type,
      invoice_title: form.invoice_title.trim(),
      invoice_tax_id: form.invoice_tax_id.trim(),
      industry_category: form.industry_category,
      industry_other: form.industry_category === "其他" ? form.industry_other.trim() : undefined,
      company_products: form.company_products.trim(),
      employee_count: Number(form.employee_count),
      annual_sales: form.annual_sales.trim(),
      profit_margin: form.profit_margin,
      goal_years: goalYears,
      revenue_growth_target: revenueTarget,
      profit_growth_target: profitTarget,
      notes: form.notes.trim()
    });
    if (payload.invoice_type === "NONE") {
      ["invoice_title", "invoice_tax_id"].forEach(field => delete payload[field]);
    }
    this.setData({ submitting: true });
    wx.showLoading({ title: "正在提交" });
    try {
      await this.request(`/api/v1/public/enrollment/${encodeURIComponent(this.data.token)}`, { method: "POST", data: payload });
      this.setData({ submitted: true });
    } catch (error) {
      wx.showModal({ title: "提交未完成", content: error.message || "请稍后重试，或联系邀请您的学长。", showCancel: false });
    } finally {
      wx.hideLoading();
      this.setData({ submitting: false });
    }
  },

  retry() {
    this.loadForm(this.data.targetShukuLocked ? this.data.form.target_shuku_org_unit_id : "");
  },

  onShareAppMessage() {
    return { title: "新学长信息登记", path: `/pages/enrollment/index?token=${encodeURIComponent(this.data.token)}` };
  }
});
