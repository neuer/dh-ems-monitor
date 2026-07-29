import { createApp } from "vue";
import { createPinia } from "pinia";

import App from "./App.vue";
import router from "./router/index.js";
import "./styles/fonts.css";
import "./styles/tokens.css";
import "./styles/base.css";

const app = createApp(App);

// 渲染期异常不再整树白屏：只记录错误本身（不展开组件实例，避免泄露内部
// 状态），Vue 跳过该子树后继续运行，shell 保持可用。
app.config.errorHandler = (error, instance, info) => {
  console.error("[dh-ems] 渲染异常：", info, error);
};

app.use(createPinia()).use(router).mount("#app");
