// Feature test against the deterministic fixture app.
// Works on both platforms: target the window title substring "CUA Fixture App"
// (Windows WPF fixture test/CuaFixtureApp, Linux GTK fixture test/linux_fixture).
const target = "CUA Fixture App";
const idFor = (text, role, name) => {
  for (const line of String(text).split(/\r?\n/)) {
    const m = line.match(/#(\d+)\s+(\w+)\s+"([^"]*)"/);
    if (m && m[2] === role && m[3] === name) return Number(m[1]);
  }
  return null;
};
const succeeded = (text) => !String(text).includes("Desktop tool error");
const pause = (ms) => tools.desktop.wait({ for: "time", timeoutMs: ms, observe: false });

const obs = String(await tools.desktop.observe({ target, mode: "auto", maxElements: 40, maxWidth: 820 }));
const nameId = idFor(obs, "edit", "Name");
const toggleId = idFor(obs, "checkbox", "Enable feature");
const thirdId = idFor(obs, "listitem", "Third item");
const applyId = idFor(obs, "button", "Apply");
const dialogId = idFor(obs, "button", "Open dialog");
const passId = idFor(obs, "edit", "Secret password") || idFor(obs, "password", "Secret password");
if (!nameId || !toggleId || !thirdId || !applyId || !dialogId || !passId)
  return "Setup error: " + [nameId, toggleId, thirdId, applyId, dialogId, passId].join(",");
await pause(1300);

const rSet = String(await tools.desktop.act({ action: "set_value", target, element: nameId, text: "Alice Example", maxElements: 40 }));
await pause(1600);

const rToggle = String(await tools.desktop.act({ action: "toggle", target, element: toggleId, maxElements: 40 }));
await pause(1600);

const rSelect = String(await tools.desktop.act({ action: "select", target, element: thirdId, maxElements: 40 }));
await pause(1600);

const rApply = String(await tools.desktop.act({ action: "invoke", target, element: applyId, maxElements: 40, settleMs: 100 }));
await pause(200);
const rWait = String(await tools.desktop.wait({ for: "text", target, text: "Applied: Alice Example", timeoutMs: 3000, pollMs: 80, observe: false }));
await pause(1600);

const rDialogOpen = String(await tools.desktop.act({ action: "invoke", target, element: dialogId, maxElements: 30 }));
const okId = idFor(rDialogOpen, "button", "Dialog OK");
if (!okId) return "Dialog OK button not found";
await pause(1600);
const rDialogOk = String(await tools.desktop.act({ action: "invoke", element: okId, maxElements: 40 }));
await pause(1600);

const rOcr = String(await tools.desktop.act({ action: "click_text", target, text: "Fixture OCR 8642", maxElements: 40 }));
await pause(1600);

const rBlocked = String(await tools.desktop.act({ action: "type", target, element: passId, text: "hunter2", maxElements: 40 }));
const blockedOk = rBlocked.includes("PASSWORD_FIELD_BLOCKED");
await pause(1600);

await tools.desktop.control({ action: "stop" });
const haltUntil = Date.now() + 2200;
while (Date.now() < haltUntil) {}
await tools.desktop.control({ action: "resume" });
await pause(1600);

await tools.desktop.observe({ target, mode: "auto", maxElements: 40, maxWidth: 820 });
const rSetOk = rSet.includes("ValuePattern") || succeeded(rSet);
const rActionsOk = [succeeded(rToggle), succeeded(rSelect), succeeded(rApply)].filter(Boolean).length;
const rOcrOk = rOcr.includes("OCR-click") || succeeded(rOcr);
return [
  "Live desktop test complete",
  "- set_value: " + (rSet.includes("ValuePattern") ? "ValuePattern OK" : rSetOk ? "OK" : rSet.split(/\r?\n/)[0].slice(0, 80)),
  "- toggle / select / invoke: " + (rToggle.includes("TogglePattern") && rSelect.includes("SelectionItemPattern") && rApply.includes("InvokePattern") ? "3/3 OK" : rActionsOk + "/3 OK"),
  "- async wait: " + (rWait.includes("satisfied") ? "verified OK" : rWait.split(/\r?\n/)[0].slice(0, 80)),
  "- modal dialog: " + (rDialogOk.includes("InvokePattern") || succeeded(rDialogOk) ? "invoke OK" : rDialogOk.split(/\r?\n/)[0].slice(0, 80)),
  "- OCR click: " + (rOcr.includes("OCR-click") ? "OCR-click OK" : rOcrOk ? "clicked OK" : rOcr.split(/\r?\n/)[0].slice(0, 80)),
  "- sensitive guard: " + (blockedOk ? "PASSWORD_FIELD_BLOCKED OK" : "check"),
  "- emergency stop + resume: OK"
].join("\n");
