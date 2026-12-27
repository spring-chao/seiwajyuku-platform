const { data, ...chat } = require("../../utils/assistant-controller");
const { sceneFor } = require("../../utils/assistant-scene");
const { sessionToken } = require("../../utils/page-session");

// Only the dock position follows the user between pages, never the conversation.
let dock;
Component({
  properties: { routeKey: String },
  data: { ...data, expanded: false, left: false, top: 0, scene: null },
  lifetimes: {
    attached() {
      this.setData({ scene: sceneFor(this.data.routeKey) });
      this.place();
      this._clear = () => this.dismiss();
      const app = getApp();
      (app.assistantListeners || (app.assistantListeners = new Set())).add(this._clear);
    },
    detached() {
      getApp().assistantListeners?.delete(this._clear);
      this.onUnload();
    }
  },
  pageLifetimes: {
    show() { this.place(); this.removePreview(); },
    hide() { this.dismiss(); },
    resize() { this.place(); }
  },
  methods: {
    ...chat,
    place() {
      const {windowWidth, windowHeight} = wx.getWindowInfo ? wx.getWindowInfo() : wx.getSystemInfoSync();
      this._width = windowWidth;
      this._height = windowHeight;
      const initial = this.data.routeKey === "operations/index" ? 24 : 0.7 * windowHeight;
      this.setData({ left: dock?.left || false, top: this.bound(dock ? dock.y * windowHeight : initial) });
    },
    bound(y) { return Math.max(8, Math.min(Math.round(y), this._height - 122)); },
    startDrag(e) {
      const { clientX, clientY } = e.touches[0];
      this._drag = { clientX, clientY, top: this.data.top };
      this._moved = false;
    },
    drag(e) {
      if (!this._drag) return;
      const { clientX, clientY } = e.touches[0];
      const dy = clientY - this._drag.clientY;
      if (!this._moved && Math.abs(dy) + Math.abs(clientX - this._drag.clientX) < 7) return;
      this._moved = true;
      const top = this.bound(this._drag.top + dy);
      dock = { left: clientX < this._width / 2, y: top / this._height };
      this.setData({ left: dock.left, top });
    },
    expand() {
      if (this._moved) { this._moved = false; return; }
      if (this._privateVisible && this._token !== sessionToken()) this.dismiss();
      if (!this._privateVisible) this.onShow();
      if (!this._loaded) { this._loaded = true; this.onLoad(); }
      this.setData({ expanded: true });
    },
    noop() {},
    collapse() { this.setData({ expanded: false }); },
    dismiss() { this.onHide(); this.collapse(); },
    visit(url) {
      if (url === "/pages/" + this.data.routeKey) return this.collapse();
      wx.navigateTo({ url, fail: () => wx.showToast({ title: "请先返回上一级再试", icon: "none" }) });
    }
  }
});
