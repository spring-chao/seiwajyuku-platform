const { request } = require("../../utils/request");
const endpoint = "/api/v1/wechat/teaching-goals";

function progressFor(items) {
  const completed = items.filter(item => item.achieved === true).length;
  return { items, completed, incomplete: items.length - completed };
}

Component({
  properties: { automatic: Boolean },
  data: { prompting: false, items: [], completed: 0, incomplete: 0, panelOpen: false, question: null, selection: "", progress: 0, total: 0, loading: false, saving: false, error: "" },
  lifetimes: {
    attached() {
      if (this.properties.automatic) this.loadGoals();
    },
    detached() {
      this.inactive = true;
    }
  },
  pageLifetimes: {
    show() {
      if (this.properties.automatic && !this.data.question && !this.data.panelOpen) this.loadGoals();
    }
  },
  methods: {
    openList() {
      this.loadGoals(true);
    },
    async loadGoals(manual = false) {
      if (this.data.loading && !manual) return;
      const automatic = this.properties.automatic && !manual;
      const attempt = this.attempt = (this.attempt || 0) + 1;
      this.setData({ loading: true, error: "", panelOpen: !automatic, prompting: automatic, question: null });
      try {
        const response = await request(endpoint, { auth: true });
        if (this.inactive || attempt !== this.attempt) return;
        const items = response.data || [];
        this.setData(progressFor(items));
        if (automatic) {
          this.queue = items.filter(item => item.prompt);
          const first = this.queue[0];
          if (first && first.reminder_key) {
            const key = "teaching-goals:" + first.reminder_key;
            try {
              if (wx.getStorageSync(key) === first.reminder_slot) return;
              wx.setStorageSync(key, first.reminder_slot);
            } catch {
              // Keep self-assessment accessible even if device storage is full.
            }
          }
          this.setData({ total: this.queue.length, progress: 0 });
          this.nextQuestion();
        }
      } catch {
        if (!this.inactive && attempt === this.attempt && !automatic) this.setData({ error: "教学目标暂时无法加载，请重试。" });
      } finally {
        if (!this.inactive && attempt === this.attempt) this.setData({ loading: false });
      }
    },
    nextQuestion() {
      const question = this.queue.shift() || null;
      this.setData({ question, selection: "", progress: question ? this.data.progress + 1 : 0 });
    },
    editGoal(event) {
      const question = this.data.items.find(item => item.key === event.currentTarget.dataset.key);
      if (question) this.setData({ question, error: "", selection: question.achieved === true ? "yes" : "" });
    },
    close() {
      if (this.data.saving) return;
      this.attempt = (this.attempt || 0) + 1;
      this.setData({ question: null, panelOpen: !this.data.prompting && Boolean(this.data.question), loading: false, error: "" });
    },
    async submit(event) {
      const { question, saving } = this.data;
      if (!question || saving) return;
      const { decision } = event.currentTarget.dataset;
      if (decision !== "yes" && decision !== "later") return;
      this.setData({ saving: true, error: "" });
      try {
        await request(endpoint + "/response", {
          method: "PUT", auth: true,
          data: { binding_id: question.binding_id, code: question.code, decision }
        });
        if (this.inactive) return;
        if (this.data.prompting) {
          this.nextQuestion();
        } else {
          const items = this.data.items.map(item =>
            item.key === question.key && decision === "yes" ? { ...item, achieved: true } : item
          );
          this.setData({ ...progressFor(items), question: null });
        }
      } catch {
        if (!this.inactive) this.setData({ error: "暂时无法保存，请重试。" });
      } finally {
        if (!this.inactive) this.setData({ saving: false });
      }
    }
  }
});
