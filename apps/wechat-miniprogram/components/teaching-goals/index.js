const { request } = require("../../utils/request");
const endpoint = "/api/v1/wechat/teaching-goals";

Component({
  properties: { automatic: Boolean },
  data: { items: [], panelOpen: false, question: null, progress: 0, total: 0, loading: false, saving: false, error: "" },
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
      if (this.properties.automatic && !this.data.question) this.loadGoals();
    }
  },
  methods: {
    async loadGoals() {
      if (this.data.loading) return;
      const automatic = this.properties.automatic;
      this.setData({ loading: true, error: "", panelOpen: !automatic });
      try {
        const response = await request(endpoint, { auth: true });
        if (this.inactive) return;
        const items = response.data || [];
        this.setData({ items });
        if (automatic) {
          this.queue = items.filter(item => item.prompt);
          this.setData({ total: this.queue.length, progress: 0 });
          this.nextQuestion();
        }
      } catch {
        if (!this.inactive && !automatic) this.setData({ error: "教学目标暂时无法加载，请重试。" });
      } finally {
        if (!this.inactive) this.setData({ loading: false });
      }
    },
    nextQuestion() {
      const question = this.queue.shift() || null;
      this.setData({ question, progress: question ? this.data.progress + 1 : 0 });
    },
    editGoal(event) {
      const question = this.data.items.find(item => item.key === event.currentTarget.dataset.key);
      if (question) this.setData({ question, error: "" });
    },
    close() {
      if (this.data.saving) return;
      this.setData({ question: null, panelOpen: Boolean(this.data.question), error: "" });
    },
    async submit(event) {
      const { question, saving } = this.data;
      if (!question || saving) return;
      const { decision } = event.currentTarget.dataset;
      this.setData({ saving: true, error: "" });
      try {
        await request(endpoint + "/response", {
          method: "PUT", auth: true,
          data: { binding_id: question.binding_id, code: question.code, decision }
        });
        if (this.inactive) return;
        if (this.properties.automatic) {
          this.nextQuestion();
        } else {
          const items = this.data.items.map(item =>
            item.key === question.key ? { ...item, achieved: decision === "yes" } : item
          );
          this.setData({ items, question: null });
        }
      } catch {
        if (!this.inactive) this.setData({ error: "暂时无法保存，请重试。" });
      } finally {
        if (!this.inactive) this.setData({ saving: false });
      }
    }
  }
});
