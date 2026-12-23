const DEFAULT_SERVER = "https://kopilka-bot-production.up.railway.app";

const els = {
  title: document.getElementById("title"),
  url: document.getElementById("url"),
  text: document.getElementById("text"),
  tags: document.getElementById("tags"),
  serverUrl: document.getElementById("serverUrl"),
  webToken: document.getElementById("webToken"),
  saveBtn: document.getElementById("saveBtn"),
  openBtn: document.getElementById("openBtn"),
  status: document.getElementById("status"),
  cfgDetails: document.getElementById("cfgDetails"),
};

function setStatus(msg, isError) {
  els.status.textContent = msg;
  els.status.style.color = isError ? "#c42b1c" : "#0067c0";
}

async function init() {
  const saved = await chrome.storage.local.get(["serverUrl", "webToken"]);
  els.serverUrl.value = saved.serverUrl || DEFAULT_SERVER;
  els.webToken.value = saved.webToken || "";
  if (!els.webToken.value) {
    els.cfgDetails.open = true;
  }

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab) {
    els.title.value = tab.title || "";
    els.url.value = tab.url || "";
    try {
      const [{ result }] = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: () => (window.getSelection ? String(window.getSelection()).trim() : ""),
      });
      if (result) els.text.value = result;
    } catch (e) {
      // Системные страницы браузера не позволяют читать выделение
    }
  }
}

els.saveBtn.addEventListener("click", async () => {
  const server = (els.serverUrl.value || DEFAULT_SERVER).trim().replace(/\/+$/, "");
  const token = (els.webToken.value || "").trim();
  if (!token) {
    els.cfgDetails.open = true;
    setStatus("Укажите WEB_TOKEN в настройках (команда /web в боте)", true);
    return;
  }
  await chrome.storage.local.set({ serverUrl: server, webToken: token });
  setStatus("Отправляю...", false);
  try {
    const resp = await fetch(`${server}/api/upload`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Kopilka-Token": token,
      },
      body: JSON.stringify({
        title: els.title.value.trim(),
        url: els.url.value.trim(),
        text: els.text.value.trim(),
        tags: els.tags.value.trim(),
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    setStatus(data.duplicate ? `Уже в Копилке (#${data.id})` : `Сохранено в Копилку (#${data.id})!`, false);
  } catch (err) {
    setStatus(`Ошибка: ${err.message}`, true);
  }
});

els.openBtn.addEventListener("click", async () => {
  const server = (els.serverUrl.value || DEFAULT_SERVER).trim().replace(/\/+$/, "");
  const token = (els.webToken.value || "").trim();
  const target = token ? `${server}/?token=${encodeURIComponent(token)}` : `${server}/`;
  chrome.tabs.create({ url: target });
});

init();
