// 临时探针：在 Node 里用桩环境跑 app.js 的「按群聊」渲染，检查四项需求的 DOM 结果
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "..", "pages", "manage", "app.js"), "utf8");

function fakeEl(id) {
  var el = {
    id,
    innerHTML: "",
    value: "",
    disabled: false,
    title: "",
    style: {},
    dataset: {},
    classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
    appendChild() {},
    remove() {},
    focus() {},
    closest() { return null; },
  };
  var text = "";
  // esc() 依赖 div.textContent -> div.innerHTML 的转义行为，这里简化实现
  Object.defineProperty(el, "textContent", {
    get() { return text; },
    set(v) {
      text = String(v);
      el.innerHTML = text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    },
  });
  return el;
}

const registry = {};
const posted = [];
global.window = {
  AstrBotPluginPage: {
    ready: async () => {},
    apiGet: async () => ({ ok: true, data: {} }),
    apiPost: async (path, body) => {
      posted.push([path, body]);
      return { ok: true, message: "已删除该群的 1 个监控" };
    },
  },
  addEventListener() {},
  confirm: () => false,
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  setInterval: () => 0,
  clearInterval: () => {},
};
global.document = {
  getElementById(id) {
    if (!registry[id]) registry[id] = fakeEl(id);
    return registry[id];
  },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement: (tag) => fakeEl(tag),
  body: fakeEl("body"),
  documentElement: fakeEl("html"),
};
global.localStorage = { getItem: () => null, setItem() {} };
global.location = { search: "" };
global.navigator = { userAgent: "node" };
global.setInterval = () => 0;
global.setTimeout = (fn) => 0;

const suffix = `\n;globalThis.__probe = {
  buildGroupViewHtml,
  buildPlayerTableHtml,
  renderMonitor,
  groupStatusHtml,
  groupDisplayLabel,
  groupHoverTip,
  purgeGroupMonitor,
  isOfficialPlatformActive,
  setPlatforms(list, active) { _platformInstances = list; _platformActive = active; },
  setState(d) { monitorData = d.data; monitorView = d.view; monitorGroupSel = d.sel; groupsStatus = d.status || {}; _groupsStatusAt = Date.now(); },
};`;

new Function(src + suffix)();
const probe = globalThis.__probe;

const data = [
  {
    nickname: "玩家甲",
    display_id: "123456",
    groups: [{ group_id: "123456789", group_name: "被踢掉的群", expired: false }],
  },
  {
    nickname: "玩家乙",
    display_id: "654321",
    groups: [{ group_id: "987654321", group_name: "正常的群", expired: false }],
  },
];

probe.setState({
  data,
  view: "group",
  sel: "123456789",
  status: {
    "123456789": { left: true, name: "被踢掉的群" },
    "987654321": { left: false, name: "正常的群" },
  },
});

const html = probe.buildGroupViewHtml();
const fails = [];
if (!html.includes("（已退出）")) fails.push("已退出的群没有标注");
if (!html.includes("删除本群监控")) fails.push("缺少删除本群监控按钮");
if (!html.includes("openAddModal(&quot;123456789&quot;)")) fails.push("添加玩家没有带上当前群号");
if (html.includes("个监控玩家")) fails.push("按群聊里仍显示统计行");
if (html.indexOf("删除本群监控") > html.indexOf("添加玩家")) fails.push("按钮顺序不对（删除应在添加左边）");

registry["monitor-content"] = fakeEl("monitor-content");
probe.renderMonitor();
const dom = registry["monitor-content"].innerHTML;
if (dom.includes("个监控玩家")) fails.push("renderMonitor 在按群聊下仍输出统计行");
if (!dom.includes("选择群聊")) fails.push("renderMonitor 没有渲染选择群聊行");

// 空列表时也要有添加入口
probe.setState({ data: [], view: "group", sel: "", status: {} });
registry["monitor-content"] = fakeEl("monitor-content");
probe.renderMonitor();
const empty = registry["monitor-content"].innerHTML;
if (!empty.includes("openAddModal()")) fails.push("按群聊空状态没有添加入口");

// 退出状态应带红
probe.setState({ data, view: "group", sel: "123456789", status: { "123456789": { left: true, name: "被踢掉的群" } } });
const st = probe.groupStatusHtml("123456789", "被踢掉的群");
if (!st.label.endsWith("（已退出）") || !st.style.includes("c62828")) fails.push("已退出样式不对: " + st.label);

// 「按玩家」视图仍然保留统计行
probe.setState({ data, view: "player", sel: "", status: {} });
registry["monitor-content"] = fakeEl("monitor-content");
probe.renderMonitor();
const playerDom = registry["monitor-content"].innerHTML;
if (!playerDom.includes("个监控玩家")) fails.push("按玩家视图丢了统计行");

// ── QQ 官方机器人（openid 群）：只显示群名，悬停不再弹提示 ──
const OFF_ID = "C7AC0000AAAABBBBCCCCDDDDEEEE1111";
const official = [
  { nickname: "官方玩家", display_id: "26420645", groups: [{ group_id: OFF_ID, group_name: "沙盒", expired: false }] },
];
probe.setState({ data: official, view: "player", sel: "", status: {} });
const phtml = probe.buildPlayerTableHtml();
if (!phtml.includes(">沙盒<")) fails.push("官方群在绑定群里没有只显示群名");
if (phtml.includes(">" + OFF_ID + "<")) fails.push("官方群在绑定群里仍然把 openid 当正文显示");
if (phtml.includes('data-gname="' + OFF_ID + '"')) fails.push("官方群悬停仍然弹出 openid");
if (probe.groupHoverTip(OFF_ID, "沙盒") !== "") fails.push("官方群悬停不该有提示");
if (probe.groupDisplayLabel(OFF_ID, "沙盒") !== "沙盒") fails.push("groupDisplayLabel 对官方群应返回群名");
if (probe.groupDisplayLabel("123456789", "正常的群") !== "123456789") fails.push("OneBot 群应仍然显示群号");
if (probe.groupHoverTip("123456789", "正常的群") !== "正常的群") fails.push("OneBot 群悬停应显示群名");

probe.setState({ data: official, view: "group", sel: OFF_ID, status: { [OFF_ID]: { left: false, name: "沙盒" } } });
const ghtml = probe.buildGroupViewHtml();
if (!ghtml.includes(">沙盒</option>")) fails.push("选择群聊里官方群没有只显示群名");
if (ghtml.includes(">" + OFF_ID + "<") || ghtml.includes(OFF_ID + " 沙盒")) fails.push("选择群聊里官方群仍然把 openid 当文字显示");

// ── QQ 官方平台：不提供「右键添加群聊」（openid 没法手打） ──
probe.setPlatforms([{ id: "botA", type: "qq_official", label: "QQ官方机器人 A" }], "botA");
if (!probe.isOfficialPlatformActive()) fails.push("平台类型判断：官方平台应为 true");
probe.setState({ data: official, view: "player", sel: "", status: {} });
const offPlayer = probe.buildPlayerTableHtml();
if (offPlayer.includes("右键可添加群聊")) fails.push("官方平台仍提示「右键可添加群聊」");

probe.setPlatforms([{ id: "onebotA", type: "aiocqhttp", label: "OneBot" }], "onebotA");
if (probe.isOfficialPlatformActive()) fails.push("平台类型判断：OneBot 应为 false");
probe.setState({ data, view: "player", sel: "", status: {} });
const obPlayer = probe.buildPlayerTableHtml();
if (!obPlayer.includes("右键可添加群聊")) fails.push("OneBot 平台的「右键添加群聊」被误删");

// ── 删除本群监控：点在沙箱里 confirm 被拦，改成点两次确认 ──
posted.length = 0;
const purgeBtn = fakeEl("purge-btn");
purgeBtn.textContent = "🗑 删除本群监控";
(async () => {
  probe.setState({ data: official, view: "group", sel: OFF_ID, status: { [OFF_ID]: { left: false, name: "沙盒" } } });
  await probe.purgeGroupMonitor(purgeBtn);
  if (posted.length) fails.push("第一次点击就发了删除请求（没有二次确认）");
  if (!/确认删除/.test(String(purgeBtn.textContent))) fails.push("第一次点击没有变成确认文案，实际: " + purgeBtn.textContent);
  await probe.purgeGroupMonitor(purgeBtn);
  if (!posted.length) fails.push("第二次点击没有发送删除请求");
  else if (posted[0][0] !== "api/group_purge" || posted[0][1].group_id !== OFF_ID) {
    fails.push("删除请求参数不对: " + JSON.stringify(posted[0]));
  }
  if (fails.length) {
    console.error("PROBE FAILED:\n - " + fails.join("\n - "));
    process.exit(1);
  }
  console.log("UI PROBE OK");
  process.exit(0);
})();
