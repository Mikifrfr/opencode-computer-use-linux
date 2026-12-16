// Windows-only example: drives Notepad, Calculator, and Paint on Windows 11.
// See examples/README.md for platform details.
const OX = 840, OY = 0;
const pause = (ms) => tools.desktop.wait({ for: "time", timeoutMs: ms, observe: false });
const errors = [];
let strokes = 0;

// ---------- 1. Notepad: launch, resize, type, verify, close ----------
await tools.desktop.launch({ app: "notepad.exe", mode: "ax", observe: false });
await pause(700);
await tools.desktop.window({ action: "set_bounds", target: "notepad.exe", x: 840, y: 0, width: 1080, height: 1080, observe: false });
await pause(650);
const noteText = "Hello from OpenCode!\n\n- Launch real apps\n- Read and type with UIA\n- OCR + screenshots\n- Draw with real mouse input\n- Verify every step";
const rType = String(await tools.desktop.act({ action: "type", target: "notepad.exe", clear: true, text: noteText, maxElements: 20, maxWidth: 640 }));
await pause(1200);
const rNoteWait = String(await tools.desktop.wait({ for: "text", target: "notepad.exe", text: "Hello from OpenCode!", timeoutMs: 2500, pollMs: 80, observe: false }));
await pause(1300);
await tools.desktop.window({ action: "close", target: "notepad.exe", observe: false });
await pause(950);

// ---------- 2. Calculator: launch, place, semantic InvokePattern buttons, verify ----------
await tools.desktop.launch({ app: "calc", mode: "ax", observe: false });
await pause(1100);
await tools.desktop.window({ action: "set_bounds", target: "calculatorapp.exe", x: 1040, y: 140, width: 740, height: 800, observe: false });
await pause(650);
const cObs = String(await tools.desktop.observe({ target: "calculatorapp.exe", mode: "ax", full: true, includeScreenshot: false, maxElements: 120 }));
const findButton = (text, name) => {
  for (const line of String(text).split(/\r?\n/)) {
    if (line.includes('button "' + name + '"')) {
      const m = line.match(/#(\d+)/);
      if (m) return Number(m[1]);
    }
  }
  return null;
};
const calcSeq = ["Wyczyść", "Siedem", "Pomnóż przez", "Osiem", "Równa się"];
const calcIds = {};
for (const name of calcSeq) {
  const id = findButton(cObs, name);
  if (!id) return "Missing calculator button: " + name;
  calcIds[name] = id;
}
for (const name of calcSeq) {
  const r = String(await tools.desktop.act({ action: "invoke", target: "calculatorapp.exe", element: calcIds[name], observe: false, settleMs: 60 }));
  if (!r.includes("InvokePattern")) errors.push("calc:" + name);
  await pause(480);
}
const rCalcWait = String(await tools.desktop.wait({ for: "text", target: "calculatorapp.exe", text: "Wyświetlana wartość to 56", timeoutMs: 2500, pollMs: 80, observe: false }));
await pause(1500);
await tools.desktop.window({ action: "close", target: "calculatorapp.exe", observe: false });
await pause(950);

// ---------- 3. Paint: launch, place, draw a sunny house with real mouse drags ----------
await tools.desktop.launch({ app: "mspaint.exe", mode: "ax", observe: false });
await pause(900);
await tools.desktop.window({ action: "set_bounds", target: "mspaint.exe", x: 840, y: 0, width: 1080, height: 1080, observe: false });
await pause(1100);

const COLORS = {
  yellow: [713, 92], orange: [689, 92], red: [665, 92], darkred: [641, 92], green: [737, 92],
  teal: [761, 92], indigo: [785, 92], purple: [809, 92], brown: [641, 116], pink: [665, 116],
  gold: [689, 116], lime: [737, 116], lightteal: [761, 116], white: [593, 92]
};
const SIZES = { xl: 420, l: 450, m: 480, s: 510, xs: 540 };
const actP = async (params) => String(await tools.desktop.act(Object.assign({ target: "mspaint.exe", observe: false, settleMs: 30 }, params)));
const pc = async (x, y) => await actP({ action: "click", x: OX + x, y: OY + y });
const pick = async (name) => { await pc(COLORS[name][0], COLORS[name][1]); };
const size = async (name) => {
  // first click focuses Paint's floating brush-size slider, second applies the value
  await pc(38, SIZES[name]);
  await pc(38, SIZES[name]);
};
const line = async (x1, y1, x2, y2) => {
  const r = await actP({ action: "drag", x: OX + x1, y: OY + y1, toX: OX + x2, toY: OY + y2 });
  if (r.includes("SendInput:drag")) strokes++; else errors.push("drag:" + x1 + "," + y1);
};
const strokesList = async (arr) => { for (const s of arr) await line(s[0], s[1], s[2], s[3]); };

// clouds — light blue
await pick("lightteal"); await size("m");
await strokesList([
  [175, 315, 320, 315], [215, 285, 295, 285], [170, 300, 230, 300], [300, 322, 370, 322],
  [540, 300, 650, 300], [575, 275, 625, 275], [645, 312, 690, 312]
]);

// sun — yellow fill + orange rays
await pick("yellow"); await size("l");
{
  const cx = 890, cy = 350, r = 58;
  const pts = [
    [cx + Math.round(r * 0.7071), cy - Math.round(r * 0.7071)], [cx + r, cy],
    [cx + Math.round(r * 0.7071), cy + Math.round(r * 0.7071)], [cx, cy + r],
    [cx - Math.round(r * 0.7071), cy + Math.round(r * 0.7071)], [cx - r, cy],
    [cx - Math.round(r * 0.7071), cy - Math.round(r * 0.7071)], [cx, cy - r]
  ];
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i], b = pts[(i + 1) % pts.length];
    await line(a[0], a[1], b[0], b[1]);
  }
  await line(860, 350, 920, 350);
  await line(890, 320, 890, 380);
}
await pick("orange"); await size("s");
await strokesList([
  [982, 350, 1020, 350], [955, 415, 983, 443], [890, 442, 890, 480], [825, 415, 797, 443],
  [798, 350, 760, 350], [825, 285, 797, 257], [890, 258, 890, 220], [955, 285, 983, 257]
]);

// meadow — green bands + lime highlights
await pick("green"); await size("l");
await strokesList([[120, 900, 1030, 900], [140, 955, 1010, 955]]);
await pick("lime"); await size("m");
await strokesList([[165, 936, 500, 931], [560, 944, 975, 938]]);

// tree — trunk/branch, canopy, lime highlights
await pick("brown"); await size("m");
await strokesList([[790, 720, 790, 885], [790, 780, 752, 740]]);
await pick("green"); await size("xl");
await strokesList([[755, 635, 835, 625], [745, 605, 805, 650], [790, 575, 840, 640]]);
await pick("lime"); await size("m");
await strokesList([[735, 590, 770, 570], [800, 640, 845, 620], [765, 625, 785, 600]]);

// house wall — golden fill strokes
await pick("gold"); await size("l");
await strokesList([[424, 655, 618, 655], [424, 705, 618, 705], [424, 755, 618, 755], [424, 805, 618, 805], [424, 850, 618, 850]]);

// chimney, then red roof fill + crisp slopes
await pick("darkred"); await size("m");
await line(608, 512, 608, 580);
await pick("red"); await size("l");
await strokesList([[518, 515, 522, 515], [500, 545, 540, 545], [480, 575, 560, 575], [455, 605, 585, 605], [420, 635, 620, 635]]);
await size("m");
await strokesList([[520, 490, 385, 628], [520, 490, 655, 628], [390, 635, 650, 635]]);

// door + knob
await pick("brown"); await size("l");
await line(520, 790, 520, 850);
await pick("yellow"); await size("xs");
await line(538, 812, 540, 812);

// window — light blue fill + indigo outline/cross
await pick("lightteal"); await size("m");
await line(505, 710, 535, 710);
await pick("indigo"); await size("xs");
await strokesList([[490, 685, 550, 685], [550, 685, 550, 735], [550, 735, 490, 735], [490, 735, 490, 685], [520, 685, 520, 735], [490, 710, 550, 710]]);

// flowers on the meadow
await pick("pink"); await size("s");
for (const p of [[190, 925], [275, 968], [845, 960], [965, 930]]) await line(p[0], p[1], p[0] + 2, p[1]);
await pick("purple"); await size("s");
for (const p of [[160, 965], [710, 952], [985, 962], [610, 935]]) await line(p[0], p[1], p[0] + 2, p[1]);
await pick("yellow"); await size("s");
for (const p of [[905, 918], [660, 965], [330, 925]]) await line(p[0], p[1], p[0] + 2, p[1]);
await pause(1200);

const okNote = (rType.includes("clipboard-paste") || rType.includes("SendInput")) && rNoteWait.includes("satisfied");
const okCalc = rCalcWait.includes("satisfied");
const okPaint = strokes >= 60 && errors.length === 0;
return [
  "Multi-app desktop automation complete",
  "- Notepad: launched, text typed and UIA-verified " + (okNote ? "OK" : "check"),
  "- Calculator: 7 × 8 = 56 via InvokePattern buttons " + (okCalc ? "OK" : "check"),
  "- Paint: launched, " + strokes + " mouse-drag strokes drawn " + (okPaint ? "OK" : "check"),
  "- Window control: launch, set bounds, close " + (errors.length === 0 ? "OK" : ("issues: " + errors.slice(0, 3).join("; ")))
].join("\n");
