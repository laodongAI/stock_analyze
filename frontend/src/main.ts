import { createApp } from "vue";
import { createPinia } from "pinia";
import ElementPlus from "element-plus";
import "element-plus/dist/index.css";
import "element-plus/theme-chalk/dark/css-vars.css";
import App from "./App.vue";
import { router } from "./router";
import { usePrefsStore } from "./stores/prefs";
import "./styles/global.css";

const app = createApp(App);
app.use(createPinia());
app.use(router);
app.use(ElementPlus);

// 主题：默认深色（盯盘护眼），偏好控制 <html> 的 dark class
const prefs = usePrefsStore();
document.documentElement.classList.toggle("dark", prefs.dark);

router.isReady().then(() => app.mount("#app"));
