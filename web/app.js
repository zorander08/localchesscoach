/* ChessCoach — клиент. Доска: Chessground (Lichess, GPL-3.0-or-later). */

import { Chessground } from "./vendor/chessground.min.js";

const $ = (id) => document.getElementById(id);

/* Набор фигур. Свободный cburnett (web/pieces/*.svg, GPLv2+) лежит в репозитории
   и работает в чистом клоне. Если рядом положили фигуры Chess.com
   (web/pieces/chesscom/*.webp — они в .gitignore из-за копирайта), проба ниже
   находит их и включает вид как на Chess.com (правила в конце style.css). */
let useChesscomPieces = false;
function pieceUrl(file) {
  return useChesscomPieces ? `pieces/chesscom/${file}.webp` : `pieces/${file}.svg`;
}
(function probePieceSet() {
  const img = new Image();
  img.onload = () => {
    useChesscomPieces = true;
    document.body.classList.remove("pieces-free");
  };
  img.onerror = () => {
    useChesscomPieces = false;
    document.body.classList.add("pieces-free");
  };
  img.src = "pieces/chesscom/wK.webp";
})();

const state = {
  fen: "",
  human: "white",
  legal: [],
  busy: false,
  gameOver: false,
  elo: 1400,
  hintLevel: 0,
  turn: "white",
  timeline: [],
  viewPly: null,
  review: null,
  imported: false,
};

let lastState = null;
let cg = null;
const reviewShown = new Set();
window.coachState = state;

const chatEl = $("chat");
const movesEl = $("moves");

/* --------------------------------------------------------------- sounds */
/* Короткие WAV из web/sounds/ (генератор: web/sounds/make_sounds.py).
   HTMLAudioElement вместо Web Audio: файлы предзагружены, а play() на
   кликах по доске проходит autoplay-политику браузера; если ход пришёл
   без жеста пользователя, play() отклоняет промис — ловим его, чтобы не
   было unhandled rejection. См. MDN Autoplay guide:
   https://developer.mozilla.org/en-US/docs/Web/Media/Guides/Autoplay
   Выбор звука по событию — как принято в шахматных UI (Lichess, sound.ts:
   capture/move + check/checkmate, троттлинг дублей; у нас — один звук на
   новый ход с приоритетом end > promote > castle > check > capture > move,
   дедуп только по росту списка ходов, поэтому повторный applyState того же
   состояния звук не дублирует):
   https://github.com/lichess-org/lila/blob/master/ui/site/src/sound.ts */
const SOUND_NAMES = ["move", "capture", "check", "castle", "promote", "end"];
const sounds = {};
for (const name of SOUND_NAMES) {
  try {
    const audio = new Audio(`sounds/${name}.wav`);
    audio.preload = "auto";
    sounds[name] = audio;
  } catch (e) {
    sounds[name] = null;
  }
}

let soundMuted = false;
try {
  const stored = localStorage.getItem("coach-muted");
  soundMuted = stored === "1" || stored === "true";
} catch (e) {}

function playSound(name) {
  if (soundMuted) return;
  const audio = sounds[name];
  if (!audio) return;
  try {
    audio.currentTime = 0;
    const played = audio.play();
    if (played && typeof played.catch === "function") played.catch(() => {});
  } catch (e) {}
}

function updateSoundButton() {
  const btn = $("btn-sound");
  if (!btn) return;
  btn.setAttribute("aria-pressed", String(soundMuted));
  btn.title = soundMuted ? "Включить звук" : "Выключить звук";
}

function toggleSound() {
  soundMuted = !soundMuted;
  try {
    localStorage.setItem("coach-muted", soundMuted ? "1" : "0");
  } catch (e) {}
  updateSoundButton();
}

function countPieces(fen) {
  if (!fen) return null;
  const board = String(fen).split(" ")[0];
  let n = 0;
  for (const ch of board) if (/[pnbrqkPNBRQK]/.test(ch)) n++;
  return n;
}

/* Звук только для НОВОГО хода: список ходов вырос относительно прошлого
   состояния. При просмотре истории (viewPosition) и повторном applyState
   того же состояния длина не растёт — звука нет. */
function soundForNewMove(prev, s) {
  if (!prev || !s || !Array.isArray(s.moves)) return null;
  const prevMoves = Array.isArray(prev.moves) ? prev.moves : [];
  if (s.moves.length <= prevMoves.length) return null;
  const last = s.moves[s.moves.length - 1] || {};
  const san = String(last.san || "");
  const uci = String(last.uci || s.last_move || "");
  if (s.game_over) return "end";
  if (san.includes("=") || uci.length === 5) return "promote";
  if (/^O-O(?:-O)?/.test(san) || san.startsWith("0-0")) return "castle";
  if (s.check || san.includes("+") || san.includes("#")) return "check";
  const timeline = Array.isArray(s.timeline) ? s.timeline : [];
  const prevFen = timeline.length >= 2 ? timeline[timeline.length - 2] : prev.fen || "";
  const before = countPieces(prevFen);
  const after = countPieces(s.fen || "");
  const captured = before != null && after != null ? after < before : san.includes("x");
  return captured ? "capture" : "move";
}

function playSoundForNewMove(prev, s) {
  const name = soundForNewMove(prev, s);
  if (name) playSound(name);
}

/* SCR40 (JS-вариант prefers-reduced-motion): https://www.w3.org/WAI/WCAG22/Techniques/client-side-script/SCR40 */
function prefersReducedMotion() {
  try {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  } catch (e) {
    return false;
  }
}

/* --------------------------------------------------------------- utils */
async function api(path, body) {
  const res = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return res.json();
}

function destsMap(legal) {
  const map = new Map();
  for (const uci of legal) {
    const from = uci.slice(0, 2);
    const to = uci.slice(2, 4);
    if (!map.has(from)) map.set(from, []);
    const arr = map.get(from);
    if (!arr.includes(to)) arr.push(to);
  }
  return map;
}

function shapesOf(arrows) {
  const out = [];
  if (!arrows) return out;
  if (arrows.best) out.push({ orig: arrows.best.slice(0, 2), dest: arrows.best.slice(2, 4), brush: "green" });
  if (arrows.threat) out.push({ orig: arrows.threat.slice(0, 2), dest: arrows.threat.slice(2, 4), brush: "red" });
  return out;
}

/* Стрелки лучшего хода — autoShapes, а не shapes: Chessground при set({fen})
   сбрасывает drawable.shapes, но autoShapes не трогает (см. configure в
   config.ts / setAutoShapes в api.ts у lichess-org/chessground), поэтому
   стрелки не мигают на каждом обновлении позиции. Плавность появления —
   класс cc-arrows-on на контейнере доски + transition opacity в style.css.
   https://github.com/lichess-org/chessground/blob/master/src/config.ts
   https://github.com/lichess-org/chessground/blob/master/src/api.ts */
function setShapesAnimated(shapes) {
  if (!cg) return;
  const list = shapes || [];
  if (typeof cg.setAutoShapes === "function") cg.setAutoShapes(list);
  else cg.setShapes(list);
  const board = $("board");
  if (board) board.classList.toggle("cc-arrows-on", list.length > 0);
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

/* --------------------------------------------------------------- board */
function initBoard() {
  cg = Chessground($("board"), {
    fen: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    orientation: "white",
    coordinates: true,
    /* animation/highlight — опции Chessground (config.ts): set({fen}) ходит
       через anim(), фигуры едут/исчезают плавно, lastMove/check — классы
       на клетках. Длительность < 70 мс Chessground отключает сам. */
    animation: { enabled: true, duration: 200 },
    highlight: { lastMove: true, check: true },
    draggable: { enabled: true, showGhost: true },
    selectable: { enabled: true },
    disableContextMenu: true,
    trustAllEvents: true,
    drawable: { enabled: true, visible: true, eraseOnClick: true },
    movable: {
      free: false,
      color: undefined,
      dests: new Map(),
      showDests: true,
      events: { after: onUserMove },
    },
  });
  window.cg = cg;
}

function setInteractive(on) {
  if (!cg) return;
  cg.set({
    movable: {
      color: on ? state.human : undefined,
      dests: destsMap(state.legal),
    },
  });
}

function onUserMove(orig, dest) {
  if (state.busy || state.gameOver) return;
  const base = orig + dest;
  const promos = state.legal.filter((u) => u.length === 5 && u.startsWith(base));
  if (promos.length) return askPromotion(base);
  sendMove(base);
}

/* отмена выбора превращения: кнопка «Отмена», клик мимо панели и Esc (см. обработчик клавиш) */
function cancelPromotion() {
  const layer = $("promo");
  if (layer.hidden) return;
  layer.hidden = true;
  if (lastState) applyState(lastState);
}

const PROMO_NAME = { q: "ферзя", r: "ладью", b: "слона", n: "коня" };

function askPromotion(base) {
  const layer = $("promo");
  const color = state.human === "white" ? "w" : "b";
  const file = "abcdefgh".indexOf(base[2]);
  /* панель привязана к видимой клетке превращения: учитываем текущую ориентацию доски.
     При перевёрнутой доске вертикаль пешки — справа, а последняя горизонталь — внизу. */
  const orientation = cg ? cg.state.orientation : state.human;
  const atTop = (state.human === "white") === (orientation === "white");
  const visualFile = orientation === "black" ? 7 - file : file;
  layer.innerHTML =
    `<div class="promo-inner ${atTop ? "top" : "bottom"}" style="left:${visualFile * 12.5}%">` +
    '<div class="choices">' +
    ["q", "r", "b", "n"]
      .map(
        (p) =>
          `<button data-p="${p}" aria-label="Превратить в ${PROMO_NAME[p]}" title="Превратить в ${PROMO_NAME[p]}" style="background-image:url('${pieceUrl(`${color}${p.toUpperCase()}`)}')"></button>`
      )
      .join("") +
    '</div><button class="cancel" aria-label="Отменить превращение">Отмена</button></div>';
  layer.hidden = false;
  layer.querySelectorAll("button[data-p]").forEach((b) => {
    b.onclick = () => {
      layer.hidden = true;
      sendMove(base + b.dataset.p);
    };
  });
  layer.querySelector(".cancel").onclick = cancelPromotion;
  layer.onclick = (e) => {
    if (e.target === layer) cancelPromotion();
  };
  /* фокус на фигурах: с клавиатуры сразу виден выбор, Esc работает как отмена */
  const first = layer.querySelector("button[data-p]");
  if (first) first.focus();
}

/* ------------------------------------------------------------ rendering */
function applyState(s) {
  const prevState = lastState;
  lastState = s;
  /* панель превращения не должна оставаться от прошлого состояния/партии */
  $("promo").hidden = true;
  state.fen = s.fen;
  state.legal = s.legal || [];
  state.human = s.human || "white";
  state.gameOver = !!s.game_over;
  state.imported = !!s.imported;
  state.turn = s.turn;
  state.timeline = s.timeline || [s.fen];
  state.viewPly = null;
  $("history-bar").hidden = true;

  const myTurn = !state.imported && s.turn === state.human && !state.gameOver && !state.busy;
  cg.set({
    fen: s.fen,
    viewOnly: false,
    turnColor: s.turn,
    check: s.check ? s.turn : false,
    lastMove: s.last_move ? [s.last_move.slice(0, 2), s.last_move.slice(2, 4)] : undefined,
    movable: { color: myTurn ? state.human : undefined, dests: destsMap(state.legal) },
  });
  setShapesAnimated(shapesOf(s.arrows));
  playSoundForNewMove(prevState, s);

  renderEval(s);
  renderMoves(s.moves || []);
  renderChart(s.moves || [], state.human);
  $("opening-name").textContent = s.opening ? `${s.opening.name} (${s.opening.eco})` : "";

  $("opp-rating").textContent = state.elo;
  $("me-rating").textContent = state.elo;
  // аватар = король своего цвета
  const humanIsWhite = state.human === "white";
  $("me-avatar").src = pieceUrl(humanIsWhite ? "wK" : "bK");
  $("opp-avatar").src = pieceUrl(humanIsWhite ? "bK" : "wK");
  renderMaterial(s);

  if (s.game_over) showResult(s);
  else $("result-layer").hidden = true;

  // кнопки зависят от состояния
  $("btn-undo").disabled = state.imported || !(s.moves && s.moves.length);
  $("btn-hint").disabled = state.imported || state.turn !== state.human || state.gameOver;
}

/* позиция из истории: доска только для просмотра */
function viewPosition(ply) {
  if (!lastState || state.busy || ply < 0 || ply >= state.timeline.length) return;
  state.viewPly = ply;
  const fen = state.timeline[ply];
  const mv = ply > 0 ? lastState.moves[ply - 1] : null;
  const lastMove = mv && mv.uci ? [mv.uci.slice(0, 2), mv.uci.slice(2, 4)] : undefined;
  cg.set({
    fen,
    viewOnly: true,
    turnColor: fen.split(" ")[1] === "w" ? "white" : "black",
    check: false,
    lastMove,
    movable: { color: undefined, dests: new Map() },
  });
  setShapesAnimated([]);
  $("history-ply").textContent = ply;
  $("history-bar").hidden = false;
  $("btn-hint").disabled = true;
  renderMoves(lastState.moves || []);

  // в режиме разбора показываем комментарий к просматриваемому ходу
  const rev = state.review && state.review[ply];
  if (rev && ["inaccuracy", "mistake", "blunder", "miss"].includes(rev.grade) && !reviewShown.has(ply)) {
    reviewShown.add(ply);
    addCoachMessage({ text: `${ply}. ${rev.san} (−${rev.loss}% шансов): ${rev.text}`, grade: rev.grade });
  }
}

function backToGame() {
  if (!lastState) return;
  const s = lastState;
  state.viewPly = null;
  $("history-bar").hidden = true;
  const myTurn = !state.imported && s.turn === state.human && !state.gameOver && !state.busy;
  cg.set({
    fen: s.fen,
    viewOnly: false,
    turnColor: s.turn,
    check: s.check ? s.turn : false,
    lastMove: s.last_move ? [s.last_move.slice(0, 2), s.last_move.slice(2, 4)] : undefined,
    movable: { color: myTurn ? state.human : undefined, dests: destsMap(state.legal) },
  });
  setShapesAnimated(shapesOf(s.arrows));
  $("btn-hint").disabled = state.imported || state.turn !== state.human || state.gameOver;
  renderMoves(s.moves || []);
}

/* ------------------------------------------------------- разбор партии */
/* Потоковый разбор вместо одного долгого ответа: fetch на
   /api/review/stream, тело читаем response.body.getReader() и разбираем
   SSE по строкам (буфер на случай разреза чанка посреди строки, префикс
   `data:`, пустые строки-разделители событий, строки `: ping` игнорируем).
   Формат SSE (пара переводов строки между событиями, `:` — комментарий,
   heartbeat им и пользуются) и getReader():
   https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events
   https://developer.mozilla.org/en-US/docs/Web/API/ReadableStream/getReader
   Прогресс по ходам и явный abort — как анализ по ply у Lichess Fishnet
   (клиент может прервать работу, не дожидаясь конца):
   https://github.com/lichess-org/fishnet/blob/main/doc/protocol.md
   Отмена — AbortController: signal уходит в fetch, abort() прерывает и
   запрос, и чтение тела:
   https://developer.mozilla.org/en-US/docs/Web/API/AbortController
   Доступность прогресса — role="progressbar" + aria-valuenow/min/max:
   https://developer.mozilla.org/en-US/docs/Web/Accessibility/ARIA/Reference/Roles/progressbar_role */
let reviewAbortController = null;
/* Растущий номер запуска: finally старого запуска не затирает состояние,
   если его сменили новая партия (startGame) или перезапуск разбора. */
let reviewRunId = 0;

function cancelReview(superseded) {
  if (superseded) {
    reviewRunId++;
    hideReviewProgress();
  }
  if (!reviewAbortController) return;
  try {
    reviewAbortController.abort();
  } catch (e) {}
}

function showReviewProgress(doneCount, totalCount) {
  const box = $("review-progress");
  if (!box) return;
  const total = Math.max(0, Number(totalCount) || 0);
  const doneN = Math.min(total, Math.max(0, Number(doneCount) || 0));
  box.hidden = false;
  const bar = $("review-progress-bar");
  if (bar) {
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", String(total));
    bar.setAttribute("aria-valuenow", String(doneN));
  }
  const fill = $("review-progress-fill");
  if (fill) fill.style.transform = `scaleX(${total ? doneN / total : 0})`;
  const label = $("review-progress-label");
  if (label) {
    label.textContent = total ? `Разбираю партию: ${doneN} из ${total}` : "Разбираю партию…";
  }
}

function hideReviewProgress() {
  const box = $("review-progress");
  if (!box) return;
  box.hidden = true;
  const bar = $("review-progress-bar");
  if (bar) {
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "0");
    bar.setAttribute("aria-valuenow", "0");
  }
  const fill = $("review-progress-fill");
  if (fill) fill.style.transform = "scaleX(0)";
  const label = $("review-progress-label");
  if (label) label.textContent = "Разбираю партию: 0 из 0";
}

function reviewMoveText(m) {
  return `${m.ply}. ${m.san} (−${m.loss}% шансов): ${m.text}`;
}

/* Слабое место/паттерн приходят готовой строкой; на всякий случай
   достаём текст и из объекта ({label}/{text}/{name}), пустое — в "". */
function summaryTextOf(value) {
  if (value == null) return "";
  if (typeof value === "string") return value.trim();
  if (typeof value === "object") {
    const t = value.label || value.text || value.name || value.title || "";
    return typeof t === "string" ? t.trim() : "";
  }
  return String(value).trim();
}

/* Итог разбора — как раньше у /api/review: state.review по ply (клик по
   истории покажет комментарий в viewPosition) + сводка в чат. Ходы, уже
   показанные потоком (свои blunder/mistake/miss), здесь не повторяем.
   Точность — по Lichess (сервер отдаёт её в accuracy); линейная
   (accuracy_linear) показывается только когда она с ней расходится. */
function finishReview(summary, moves, alreadyShownPlys) {
  const sm = summary || {};
  const list = moves || [];
  state.review = {};
  reviewShown.clear();
  for (const m of list) {
    if (m && m.ply != null) state.review[m.ply] = m;
  }
  const acc = sm.accuracy ?? 0;
  const accLinear = sm.accuracy_linear;
  const accuracyText =
    accLinear != null && Number(accLinear) !== Number(acc)
      ? `${acc}% по Lichess, ${accLinear}% линейно`
      : `${acc}% по Lichess`;
  const weakness = summaryTextOf(sm.weakness);
  const phrase = summaryTextOf(sm.phrase);
  const phaseLabels = { opening: "дебют", middlegame: "середина", endgame: "эндшпиль" };
  const phaseParts = [];
  if (sm.phases && typeof sm.phases === "object") {
    for (const key of ["opening", "middlegame", "endgame"]) {
      const v = sm.phases[key];
      if (v != null) phaseParts.push(`${phaseLabels[key]} ${v}%`);
    }
  }
  addCoachMessage({
    text:
      `Разбор: точность ${accuracyText} (${sm.mine ?? 0} твоих ходов). ` +
      (phaseParts.length ? `По фазам: ${phaseParts.join(", ")}. ` : "") +
      `Зевков: ${sm.blunders ?? 0}, ошибок: ${sm.mistakes ?? 0}, неточностей: ${sm.inaccuracies ?? 0}` +
      (sm.misses ? `, упущенных шансов: ${sm.misses}` : "") +
      (weakness ? `. Слабое место: ${weakness}` : "") +
      (phrase ? `. Паттерн: ${phrase}` : "") +
      `. Ошибки сохранены в тренажёр — повторяй их через кнопку «Тренажёр».`,
  });
  const shown = alreadyShownPlys || new Set();
  for (const ply of shown) reviewShown.add(ply);
  const worst = list
    .filter((m) => ["miss", "mistake", "blunder"].includes(m.grade) && m.color === state.human)
    .sort((a, b) => b.loss - a.loss)
    .slice(0, 3);
  for (const m of worst) {
    if (shown.has(m.ply)) continue;
    addCoachMessage({ text: reviewMoveText(m), grade: m.grade });
    reviewShown.add(m.ply);
  }
  addCoachMessage({ text: "Кликни по любому ходу в списке — открою позицию и разбор к ней." });
}

async function reviewGame() {
  if (reviewAbortController) {
    cancelReview(true); /* перезапуск: идущий поток прерываем, новый владеет состоянием */
  } else if (state.busy || !lastState || !(lastState.moves || []).length) {
    return;
  }
  if (!lastState || !(lastState.moves || []).length) {
    state.busy = false;
    const btn0 = $("btn-review");
    if (btn0) btn0.disabled = false;
    hideReviewProgress();
    return;
  }
  const runId = ++reviewRunId;
  const controller = new AbortController();
  reviewAbortController = controller;
  state.busy = true;
  setInteractive(false);
  const btnReview = $("btn-review");
  if (btnReview) btnReview.disabled = true;
  showReviewProgress(0, 0);
  showThinking("Разбираю партию…");
  const streamedMoves = [];
  const streamedPlys = new Set();
  const streamedBadPlys = new Set();
  let totalMoves = 0;
  let streamedSummary = null;
  let gotDone = false;
  let streamError = null;
  try {
    const res = await fetch("/api/review/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`Сервер вернул ${res.status}`);
    if (!res.body || typeof res.body.getReader !== "function") {
      throw new Error("Браузер не поддерживает потоковое чтение ответа");
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    const handleSseLine = (rawLine) => {
      const line = String(rawLine).replace(/\r$/, "");
      if (!line) return; /* пустая строка-разделитель события */
      if (line.startsWith(":")) return; /* `: ping` — heartbeat, не данные */
      if (!line.startsWith("data:")) return;
      const payload = line.slice("data:".length).trim();
      if (!payload) return;
      let evt;
      try {
        evt = JSON.parse(payload);
      } catch (e) {
        return;
      }
      if (!evt || typeof evt !== "object") return;
      if (evt.type === "start") {
        totalMoves = Math.max(0, Number(evt.total) || 0);
        showReviewProgress(0, totalMoves);
      } else if (evt.type === "move") {
        const mv = evt.move;
        const ply = mv && mv.ply != null ? mv.ply : evt.i;
        if (Number(evt.total) > 0) totalMoves = Number(evt.total);
        clearThinking();
        showReviewProgress(Number(evt.i) || Number(ply) || streamedMoves.length + 1, totalMoves);
        if (!mv || ply == null || streamedPlys.has(ply)) return;
        streamedPlys.add(ply);
        streamedMoves.push(mv);
        /* свой плохой ход показываем сразу, не ждём конца разбора */
        if (mv.color === state.human && ["blunder", "mistake", "miss"].includes(mv.grade)) {
          streamedBadPlys.add(ply);
          addCoachMessage({ text: reviewMoveText(mv), grade: mv.grade });
        }
      } else if (evt.type === "done") {
        gotDone = true;
        streamedSummary = evt.summary || {};
        if (Number(streamedSummary.moves) > 0) totalMoves = Number(streamedSummary.moves);
        showReviewProgress(totalMoves || streamedMoves.length, totalMoves || streamedMoves.length);
      } else if (evt.type === "error") {
        streamError = String(evt.message || "неизвестная ошибка");
      }
    };
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 1);
          handleSseLine(line);
        }
        if (streamError) break;
      }
      buffer += decoder.decode(); /* остаток после последнего чанка */
      if (buffer) handleSseLine(buffer);
    } finally {
      try {
        if (streamError) await reader.cancel();
      } catch (e) {}
      try {
        reader.releaseLock();
      } catch (e) {}
    }
    if (controller.signal.aborted) return; /* отмена: finally вернёт состояние в норму */
    if (streamError) {
      clearThinking();
      hideReviewProgress();
      addCoachMessage({ text: "Разбор не вышел: " + streamError });
      return;
    }
    if (!gotDone) throw new Error("Поток разбора завершился раньше времени");
    clearThinking();
    finishReview(streamedSummary || {}, streamedMoves, streamedBadPlys);
  } catch (err) {
    if (controller.signal.aborted || (err && err.name === "AbortError")) {
      return; /* отменено пользователем/новой партией: без fallback и без шума */
    }
    if (streamError) {
      clearThinking();
      hideReviewProgress();
      addCoachMessage({ text: "Разбор не вышел: " + streamError });
      return;
    }
    /* сеть / 500 / нет потокового тела / преждевременный конец потока —
       аккуратный fallback на старый /api/review целиком */
    showReviewProgress(0, 0);
    showThinking("Разбираю партию…");
    try {
      const r = await api("/api/review", {});
      if (controller.signal.aborted) return;
      clearThinking();
      finishReview(r.summary || {}, r.moves || [], streamedBadPlys);
    } catch (fallbackErr) {
      if (controller.signal.aborted) return;
      clearThinking();
      addCoachMessage({ text: "Разбор не вышел: " + fallbackErr.message });
    }
  } finally {
    const superseded = runId !== reviewRunId;
    if (reviewAbortController === controller) reviewAbortController = null;
    const btn = $("btn-review");
    if (!superseded) {
      hideReviewProgress();
      clearThinking();
      state.busy = false;
      if (btn) btn.disabled = false;
      if (lastState) {
        applyState(lastState);
        /* после разбора оставляем доску с партией, а не экран результата:
           результат уже в сводке чата, а по ходам хочется кликать */
        if (lastState.game_over) $("result-layer").hidden = true;
      }
    } else if (btn && !reviewAbortController) {
      /* сменила новая партия (startGame): доской/busy владеет она,
         но кнопка «Разбор» больше не заперта старым запуском */
      btn.disabled = false;
    }
  }
}

const PIECE_FILE = { p: "P", n: "N", b: "B", r: "R", q: "Q", k: "K" };const PIECE_NAME = { p: "пешка", n: "конь", b: "слон", r: "ладья", q: "ферзь", k: "король" };

function capturedHtml(list, color, fresh) {
  return (list || [])
    .map(
      (p, idx) =>
        `<img${fresh && fresh.has(idx) ? ' class="cc-new"' : ""} src="${pieceUrl(`${color}${PIECE_FILE[p] || "P"}`)}" alt="${PIECE_NAME[p] || p}">`
    )
    .join("");
}

/* Индексы фигур, которых не было в прошлом рендере (с учётом повторов):
   fade-in только для по-настоящему новых, а не для всего списка при каждом
   applyState. prevCaptured* === null до первого рендера — без анимации. */
let prevCapturedMe = null;
let prevCapturedOpp = null;

function freshIndexes(prevList, nextList) {
  const fresh = new Set();
  if (!prevList) return fresh;
  const remaining = new Map();
  for (const p of prevList) remaining.set(p, (remaining.get(p) || 0) + 1);
  (nextList || []).forEach((p, idx) => {
    const left = remaining.get(p) || 0;
    if (left > 0) remaining.set(p, left - 1);
    else fresh.add(idx);
  });
  return fresh;
}

function renderMaterial(s) {
  const diff = s.material ? s.material.diff / 100 : 0; // плюс у белых
  const mine = state.human === "white" ? diff : -diff;
  const fmt = (v) => (Math.abs(v) >= 0.05 ? "+" + Math.abs(v).toFixed(1) : "");
  $("me-mat").textContent = mine > 0 ? fmt(mine) : "";
  $("opp-mat").textContent = mine < 0 ? fmt(mine) : "";
  // съеденные: я беру фигуры соперника, соперник — мои
  const cap = s.captured || { white: [], black: [] };
  const iAmWhite = state.human === "white";
  const meList = iAmWhite ? cap.white : cap.black;
  const oppList = iAmWhite ? cap.black : cap.white;
  $("me-captured").innerHTML = capturedHtml(meList, iAmWhite ? "b" : "w", freshIndexes(prevCapturedMe, meList));
  $("opp-captured").innerHTML = capturedHtml(oppList, iAmWhite ? "w" : "b", freshIndexes(prevCapturedOpp, oppList));
  prevCapturedMe = (meList || []).slice();
  prevCapturedOpp = (oppList || []).slice();
}

/* график шансов по ходу партии (с точки зрения игрока) */
let lastChartPath = "";

function renderChart(moves, human) {
  const svg = $("chart");
  const n = (moves || []).length;
  if (!n) { svg.innerHTML = ""; lastChartPath = ""; return; }
  const W = 100, H = 28;
  const x = (ply) => (ply / n) * W;
  const y = (wp) => H - (wp / 100) * H;
  let last = 50;
  let d = `M0,${y(last).toFixed(1)}`;
  (moves || []).forEach((m, i) => {
    if (m.wp != null) last = human === "white" ? m.wp : 100 - m.wp;
    d += ` L${x(i + 1).toFixed(1)},${y(last).toFixed(1)}`;
  });
  /* та же линия повторно не перерисовывается и не анимируется заново */
  if (d === lastChartPath) return;
  lastChartPath = d;
  svg.innerHTML =
    `<line x1="0" y1="${H / 2}" x2="${W}" y2="${H / 2}" stroke="rgba(255,255,255,.18)" stroke-width="0.4"></line>` +
    `<path d="${d} L${W},${H} L0,${H} Z" fill="rgba(255,255,255,.14)"></path>` +
    `<path class="cc-chart-line" d="${d}" fill="none" stroke="rgba(255,255,255,.6)" stroke-width="0.8"></path>`;
  /* Линия рисуется слева направо: dasharray = полная длина пути
     (SVGGeometryElement.getTotalLength), offset уезжает в 0 по transition.
     https://developer.mozilla.org/en-US/docs/Web/API/SVGGeometryElement/getTotalLength */
  const line = svg.querySelector(".cc-chart-line");
  if (line && typeof line.getTotalLength === "function" && !prefersReducedMotion()) {
    try {
      const len = line.getTotalLength();
      if (len > 0) {
        line.style.strokeDasharray = String(len);
        line.style.strokeDashoffset = String(len);
        void line.getBoundingClientRect(); /* зафиксировать старт transition */
        line.classList.add("cc-draw");
        requestAnimationFrame(() => {
          line.style.strokeDashoffset = "0";
        });
      }
    } catch (e) {}
  }
}

/* Число оценки плавно доезжает до нового значения на requestAnimationFrame
   (колбэк перед перерисовкой, отмена — cancelAnimationFrame):
   https://developer.mozilla.org/en-US/docs/Web/API/Window/requestAnimationFrame
   Полоска при этом по-прежнему едет своим transition: height .35s в CSS. */
let evalAnimFrame = null;
let evalAnimValue = null;
let evalAnimKind = null;
let evalAnimTargetValue = null;
let evalAnimTargetKind = null;

function formatEvalValue(kind, value) {
  if (kind === "mate") {
    const m = Math.round(value);
    return (m > 0 ? "+M" : m < 0 ? "-M" : "M") + Math.abs(m);
  }
  return (value >= 0 ? "+" : "") + Number(value).toFixed(1);
}

function renderEval(s) {
  const pct = Math.max(3, Math.min(97, s.winpct_white ?? 50));
  const flipped = cg ? cg.state.orientation === "black" : false;
  const fill = $("eval-fill");
  fill.style.height = pct + "%";
  fill.classList.toggle("flipped", flipped);

  const targetKind = s.mate ? "mate" : "eval";
  const targetValue = s.mate ? Number(s.mate) : Number(s.eval || 0);
  const targetText = formatEvalValue(targetKind, targetValue);
  const num = $("eval-num");
  const bar = $("evalbar");
  const coachSub = $("coach-sub");
  const applyText = (txt) => {
    num.textContent = txt;
    /* у цифры своя тёмная плашка в CSS, поэтому она читаема на любом фоне;
       доступное название шкалы держим в синхроне с видимой цифрой */
    if (bar) bar.setAttribute("aria-label", "Оценка позиции: " + txt);
    if (coachSub) coachSub.textContent = "Stockfish 19 · " + txt;
  };

  /* тот же целевой кадр уже анимируется — не перезапускаем */
  if (
    evalAnimFrame != null &&
    evalAnimTargetKind === targetKind &&
    evalAnimTargetValue === targetValue
  ) {
    return;
  }
  if (evalAnimFrame != null) {
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(evalAnimFrame);
    evalAnimFrame = null;
  }

  const fromValue =
    evalAnimKind === targetKind && evalAnimValue != null ? evalAnimValue : null;
  const signFlip =
    targetKind === "mate" &&
    fromValue != null &&
    Math.sign(fromValue) !== Math.sign(targetValue);
  if (
    prefersReducedMotion() ||
    typeof requestAnimationFrame !== "function" ||
    fromValue == null ||
    signFlip ||
    fromValue === targetValue
  ) {
    evalAnimValue = targetValue;
    evalAnimKind = targetKind;
    evalAnimTargetValue = targetValue;
    evalAnimTargetKind = targetKind;
    applyText(targetText);
    return;
  }

  evalAnimTargetValue = targetValue;
  evalAnimTargetKind = targetKind;
  let startTime = null;
  const tick = (now) => {
    if (startTime == null) startTime = now;
    const t = Math.min(1, (now - startTime) / 300);
    const eased = 1 - Math.pow(1 - t, 3);
    const value = fromValue + (targetValue - fromValue) * eased;
    evalAnimValue = value;
    evalAnimKind = targetKind;
    applyText(formatEvalValue(targetKind, value));
    if (t < 1) {
      evalAnimFrame = requestAnimationFrame(tick);
    } else {
      evalAnimFrame = null;
      evalAnimValue = targetValue;
      applyText(targetText);
    }
  };
  evalAnimFrame = requestAnimationFrame(tick);
}

const GRADE_ICON = {
  brilliant: "!!", great: "!", best: "★", excellent: "✓", good: "✓",
  book: "≡", inaccuracy: "?!", mistake: "?", blunder: "??", miss: "✗",
};

/* pop-in значка грейда — только у свежего последнего хода и один раз:
   renderMoves пересоздаёт весь список на каждом applyState, без этого
   трекинга анимация срабатывала бы на все значки при каждом рендере */
let lastPoppedPly = -1;

function renderMoves(moves) {
  if (!moves.length) lastPoppedPly = -1;
  movesEl.innerHTML = "";
  for (let i = 0; i < moves.length; i += 2) {
    const row = document.createElement("div");
    row.className = "mrow";
    const num = document.createElement("div");
    num.className = "mnum";
    num.textContent = i / 2 + 1 + ".";
    row.appendChild(num);
    for (let k = 0; k < 2; k++) {
      const mv = moves[i + k];
      const cell = document.createElement("div");
      if (!mv) { row.appendChild(cell); continue; }
      const ply = i + k + 1;
      cell.className = "mv " + (mv.grade || "") + (state.viewPly === ply ? " active" : "");
      cell.dataset.ply = ply;
      /* полный ход в подсказке: обрезанный многоточием SAN всё равно доступен целиком */
      cell.title = mv.san + " — разобрать эту позицию";
      cell.setAttribute("role", "button");
      cell.tabIndex = 0;
      cell.setAttribute("aria-label", "Ход " + mv.san + " — посмотреть позицию после него");
      const ic = GRADE_ICON[mv.grade];
      const isFreshLast = i + k === moves.length - 1 && ply !== lastPoppedPly;
      if (isFreshLast) lastPoppedPly = ply;
      cell.innerHTML =
        `<span class="san">${escapeHtml(mv.san)}</span>` +
        (ic ? `<span class="ic${isFreshLast ? " cc-pop" : ""}">${ic}</span>` : "");
      cell.onclick = () => viewPosition(ply);
      cell.onkeydown = (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); viewPosition(ply); }
      };
      row.appendChild(cell);
    }
    movesEl.appendChild(row);
  }
  const active = movesEl.querySelector(".mv.active");
  if (active) active.scrollIntoView({ block: "nearest" });
  else movesEl.scrollTop = movesEl.scrollHeight;
}

const TIP_SVG =
  '<svg class="msg-tip" viewBox="0 0 15 22" fill="none" xmlns="http://www.w3.org/2000/svg">' +
  '<path d="M0 14C8.4 14 12.8333 4.66667 15 0V22C15 22 3.5 22 0 14Z"></path></svg>';

function coachRow(inner) {
  const row = document.createElement("div");
  row.className = "chat-row";
  const av = document.createElement("img");
  av.className = "chat-avatar";
  av.src = "coach.png";
  av.alt = "Тренер";
  const wrap = document.createElement("div");
  wrap.className = "msg-wrap";
  wrap.innerHTML = TIP_SVG;
  wrap.appendChild(inner);
  row.appendChild(av);
  row.appendChild(wrap);
  return row;
}

function addCoachMessage({ text, grade, source }) {
  if (!text) return;
  const el = document.createElement("div");
  el.className = "msg " + (grade || "") + (String(text).includes("\n") ? " multiline" : "");
  const label =
    {
      brilliant: "Блестяще", great: "Единственный ход", best: "Лучший ход",
      excellent: "Отлично", good: "Хорошо", book: "Теория",
      inaccuracy: "Неточность", mistake: "Ошибка", blunder: "Зевок", miss: "Упущенный шанс",
    }[grade] || "";
  const sourceLabel =
    source === "llm" ? "локальная модель" : source === "engine" ? "движок" : "факты и шаблон";
  el.innerHTML =
    (label ? `<span class="tag cc-pop">${label}</span>` : "") +
    escapeHtml(text) +
    (source ? `<span class="src">${sourceLabel}</span>` : "");
  chatEl.appendChild(coachRow(el));
  chatEl.scrollTop = chatEl.scrollHeight;
}

function addCandidateChoices(candidates) {
  const group = document.createElement("div");
  group.className = "move-candidates";
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "Кандидатные ходы по оценке движка");
  for (const [index, candidate] of candidates.entries()) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "move-candidate";
    button.setAttribute("aria-label", `Кандидат ${index + 1}: ${candidate.move}, оценка ${candidate.eval}. Показать линию.`);
    const title = document.createElement("strong");
    title.textContent = `${index + 1}. ${candidate.move} · ${candidate.eval}`;
    const line = document.createElement("span");
    line.textContent = candidate.line;
    button.append(title, line);
    if (candidate.reason) {
      const reason = document.createElement("span");
      reason.className = "candidate-reason";
      reason.textContent = candidate.reason;
      button.appendChild(reason);
    }
    button.addEventListener("click", () => {
      setShapesAnimated([{ orig: candidate.uci.slice(0, 2), dest: candidate.uci.slice(2, 4), brush: "green" }]);
      addCoachMessage({ text: `Линия после ${candidate.move}: ${candidate.line}. ${candidate.reason ? `Вариант отмечен: ${candidate.reason}. ` : "Тактической метки в короткой линии нет. "}Оценка ${candidate.eval} для стороны, чей ход. Проверь ответ соперника в этой линии.`, source: "engine" });
    });
    group.appendChild(button);
  }
  chatEl.appendChild(coachRow(group));
  chatEl.scrollTop = chatEl.scrollHeight;
}

function showThinking(text) {
  clearThinking();
  const el = document.createElement("div");
  el.className = "msg thinking";
  el.id = "thinking";
  el.textContent = text || "Соперник думает…";
  /* три пульсирующие точки: пустые span с aria-hidden — текст пузыря
     и контракт showThinking/clearThinking не меняются */
  const dots = document.createElement("span");
  dots.className = "cc-typing";
  dots.setAttribute("aria-hidden", "true");
  dots.innerHTML = "<i></i><i></i><i></i>";
  el.appendChild(dots);
  chatEl.appendChild(coachRow(el));
  chatEl.scrollTop = chatEl.scrollHeight;
}

function clearThinking() {
  const el = $("thinking");
  if (!el) return;
  /* удаляем строку целиком: иначе после «думает…» остаётся пустая строка с аватаром */
  const row = el.closest(".chat-row");
  (row || el).remove();
}

function showResult(s) {
  const layer = $("result-layer");
  const humanWon =
    (s.result === "1-0" && state.human === "white") ||
    (s.result === "0-1" && state.human === "black");
  const title =
    s.result === "1/2-1/2" ? "Ничья" : humanWon ? "Ты выиграл!" : "Ты проиграл";
  const mine = (s.moves || []).filter((m) => m.color === state.human);
  const cnt = (g) => mine.filter((m) => m.grade === g).length;
  const losses = mine.filter((m) => m.loss != null).map((m) => m.loss);
  const avgLoss = losses.length ? losses.reduce((a, b) => a + b, 0) / losses.length : 0;
  const accuracy = Math.max(0, Math.min(100, Math.round(100 - avgLoss)));
  const stats = [`точность ${accuracy}%`];
  if (cnt("blunder")) stats.push(`зевков: ${cnt("blunder")}`);
  if (cnt("mistake")) stats.push(`ошибок: ${cnt("mistake")}`);
  if (cnt("inaccuracy")) stats.push(`неточностей: ${cnt("inaccuracy")}`);
  if (cnt("brilliant") + cnt("great")) stats.push(`сильных ходов: ${cnt("brilliant") + cnt("great")}`);
  layer.innerHTML =
    `<div class="box"><h3>${title}</h3>` +
    (stats.length ? `<p class="result-stats">${stats.join(" · ")}</p>` : "") +
    `<div class="result-actions">` +
    `<button class="btn" id="review-game">Разбор партии</button>` +
    `<button class="btn primary" id="again">Новая партия</button></div></div>`;
  layer.hidden = false;
  $("again").onclick = () => newGame();
  $("review-game").onclick = () => {
    layer.hidden = true;
    reviewGame();
  };
  /* партия окончена — фокус сразу на действия, а не на доске */
  $("again").focus({ preventScroll: true });
}

/* ------------------------------------------------------------ game flow */
/* Переход лобби → игра: fade оверлея (250 мс) + входной сдвиг основного
   layout; при reduced-motion — мгновенно. */
let overlayHideTimer = null;
let appEnterTimer = null;

function hideOverlayAnimated() {
  const ov = $("overlay");
  if (!ov || ov.hidden) return;
  if (prefersReducedMotion()) {
    ov.hidden = true;
    return;
  }
  ov.classList.add("cc-leaving");
  if (overlayHideTimer != null) clearTimeout(overlayHideTimer);
  overlayHideTimer = setTimeout(() => {
    overlayHideTimer = null;
    ov.hidden = true;
    ov.classList.remove("cc-leaving");
  }, 250);
}

function showOverlay() {
  const ov = $("overlay");
  if (overlayHideTimer != null) {
    clearTimeout(overlayHideTimer);
    overlayHideTimer = null;
  }
  ov.classList.remove("cc-leaving");
  ov.hidden = false;
}

function enterGameAnimation() {
  const app = document.querySelector(".app");
  if (!app || prefersReducedMotion()) return;
  app.classList.remove("cc-enter");
  void app.offsetWidth; /* перезапуск анимации при повторном входе */
  app.classList.add("cc-enter");
  if (appEnterTimer != null) clearTimeout(appEnterTimer);
  appEnterTimer = setTimeout(() => {
    app.classList.remove("cc-enter");
    appEnterTimer = null;
  }, 300);
}

async function sendMove(uci) {
  if (state.imported) return;
  state.busy = true;
  setInteractive(false);
  try {
    let s = await api("/api/move", { uci });
    if (s.coach) addCoachMessage(s.coach);
    applyState(s);
    if (s.opponent_to_move && !s.game_over) {
      showThinking();
      s = await api("/api/opponent", {});
      clearThinking();
      applyState(s);
    }
  } catch (err) {
    clearThinking();
    addCoachMessage({ text: "Не получилось: " + err.message });
    if (lastState) applyState(lastState);
  } finally {
    state.busy = false;
    state.hintLevel = 0;
    if (lastState) applyState(lastState);
  }
}

let pickColor = "white";

async function startGame(color, elo, useLlm) {
  cancelReview(true); /* новая партия прерывает идущий разбор; дальше состоянием владеет startGame */
  hideOverlayAnimated();
  enterGameAnimation();
  /* новая партия: анимации свежего хода/съеденных фигур начинаем с нуля */
  lastPoppedPly = -1;
  lastChartPath = "";
  prevCapturedMe = [];
  prevCapturedOpp = [];
  chatEl.innerHTML = "";
  $("result-layer").hidden = true;
  state.review = null;
  reviewShown.clear();
  evalAnimValue = null;
  evalAnimKind = null;
  state.elo = elo;
  state.busy = true;
  setInteractive(false);
  try {
    const s = await api("/api/new", { color, elo, use_llm: useLlm });
    cg.set({ orientation: s.human });
    applyState(s);
    addCoachMessage({
      text: "Поехали. Я разбираю каждый твой ход. Подсказка сначала даёт намёк, а не ответ.",
    });
    if (s.turn !== s.human && !s.game_over) {
      showThinking();
      const s2 = await api("/api/opponent", {});
      clearThinking();
      applyState(s2);
    }
  } catch (err) {
    addCoachMessage({ text: "Ошибка запуска: " + err.message });
  } finally {
    state.busy = false;
    const btnReview = $("btn-review");
    if (btnReview) btnReview.disabled = false;
    hideReviewProgress();
    if (lastState) applyState(lastState);
  }
}

function newGame() {
  cancelReview(); /* «Новая партия» прерывает поток разбора (finally вернёт busy/кнопку в норму) */
  /* слой результата прячем, чтобы лобби не открывалось поверх него;
     при отмене лобби после оконченной партии результат вернётся (см. modal-cancel) */
  $("result-layer").hidden = true;
  $("promo").hidden = true;
  showOverlay();
  $("modal-start").focus({ preventScroll: true });
}

/* ------------------------------------------------------------ тренажёр */
/* Повторение ошибок в модалке, по образцу Practice у Chess.com: одна
   позиция — один ход игрока — мгновенная обратная связь сервера —
   следующая карточка. Кнопка «Следующая» есть всегда; автопереход
   через 1.2 с отменяется любым взаимодействием с модалкой (pointerenter
   результата/кнопки, фокус), чтобы текст разбора не уезжал из-под рук:
   https://support.chess.com/en/articles/8724749-what-is-practice-on-chess-com
   https://www.chess.com/news/view/new-improve-key-skills-with-practice
   Доска — второй экземпляр Chessground на #drill-board: movable с
   free=false, color стороны хода и dests (config.ts); при закрытии
   модалки — destroy() (api.ts: unbind всех событий доски), ссылку
   обнуляем, контейнер чистим:
   https://github.com/lichess-org/chessground/blob/master/src/config.ts
   https://github.com/lichess-org/chessground/blob/master/src/api.ts
   Модалка: role="dialog" aria-modal="true", фокус внутри при открытии,
   Tab не выходит наружу, Escape закрывает, фокус возвращается на
   кнопку открытия, фон на время открытия — inert (паттерн MDN):
   https://developer.mozilla.org/en-US/docs/Web/Accessibility/ARIA/Attributes/aria-modal
   Легальные ходы для dests: план сервера ходов не отдаёт (только fen),
   а основной доске список legal присылает /api/state. Поэтому ниже —
   свой генератор легальных ходов по FEN (полный: пешки/взятие на
   проходе/превращение/рокировка, фильтр «свой король не под шахом»);
   сервер всё равно проверяет ход в /api/drill/answer и отвечает 400
   на нелегальный — там ход просто не засчитывается. */
const DRILL_AUTO_NEXT_MS = 1200;
const DRILL_FILES = "abcdefgh";

let drillCg = null;
let drillOpen = false;
let drillSeq = 0;
let drillPlan = null;
let drillCards = [];
let drillIndex = 0;
let drillCorrect = 0;
let drillAnswered = 0;
let drillBusy = false;
let drillDone = false;
let drillCurrentCard = null;
let drillLegal = [];
let drillTurnColor = "white";
let drillCurrentInCheck = false;
let drillNextTimer = null;
let drillReturnFocus = null;

function drillSqIndex(f, r) { return (8 - r) * 8 + f; }
function drillSqKey(f, r) { return DRILL_FILES[f] + r; }
function drillPieceColor(piece) {
  if (!piece) return null;
  return piece === piece.toUpperCase() ? "w" : "b";
}

function drillParseFen(fen) {
  const parts = String(fen || "").trim().split(/\s+/);
  const board = new Array(64).fill(null);
  const rows = (parts[0] || "").split("/");
  for (let ri = 0; ri < 8 && ri < rows.length; ri++) {
    let f = 0;
    for (const ch of rows[ri]) {
      if (/\d/.test(ch)) { f += Number(ch); continue; }
      if (f >= 0 && f < 8) board[drillSqIndex(f, 8 - ri)] = ch;
      f++;
    }
  }
  return {
    board,
    turn: parts[1] === "b" ? "b" : "w",
    castling: new Set((parts[2] || "-").split("")),
    ep: parts[3] && parts[3] !== "-" ? parts[3] : null,
  };
}

function drillAttacked(board, tf, tr, byWhite) {
  const at = (f, r) => (f >= 0 && f < 8 && r >= 1 && r <= 8 ? board[drillSqIndex(f, r)] : null);
  const pawn = byWhite ? "P" : "p";
  const pawnRow = byWhite ? tr - 1 : tr + 1;
  for (const df of [-1, 1]) if (at(tf + df, pawnRow) === pawn) return true;
  const knight = byWhite ? "N" : "n";
  for (const [df, dr] of [[1, 2], [2, 1], [2, -1], [1, -2], [-1, -2], [-2, -1], [-2, 1], [-1, 2]]) {
    if (at(tf + df, tr + dr) === knight) return true;
  }
  const king = byWhite ? "K" : "k";
  for (let df = -1; df <= 1; df++) {
    for (let dr = -1; dr <= 1; dr++) {
      if ((df || dr) && at(tf + df, tr + dr) === king) return true;
    }
  }
  const bishop = byWhite ? "B" : "b";
  const rook = byWhite ? "R" : "r";
  const queen = byWhite ? "Q" : "q";
  const slide = (dirs, chars) => {
    for (const [df, dr] of dirs) {
      let f = tf + df;
      let r = tr + dr;
      while (f >= 0 && f < 8 && r >= 1 && r <= 8) {
        const p = at(f, r);
        if (p) {
          if (chars.includes(p)) return true;
          break;
        }
        f += df;
        r += dr;
      }
    }
    return false;
  };
  return (
    slide([[1, 1], [1, -1], [-1, 1], [-1, -1]], bishop + queen) ||
    slide([[1, 0], [-1, 0], [0, 1], [0, -1]], rook + queen)
  );
}

function drillFindKing(board, white) {
  const king = white ? "K" : "k";
  for (let i = 0; i < 64; i++) {
    if (board[i] === king) return { f: i % 8, r: 8 - Math.floor(i / 8) };
  }
  return null;
}

function drillApplyOnBoard(board, move) {
  const next = board.slice();
  const fromIdx = drillSqIndex(move.fromF, move.fromR);
  const toIdx = drillSqIndex(move.toF, move.toR);
  const piece = next[fromIdx];
  next[fromIdx] = null;
  if (move.epCapture) next[drillSqIndex(move.toF, move.fromR)] = null;
  next[toIdx] = move.promo && piece
    ? (drillPieceColor(piece) === "w" ? move.promo.toUpperCase() : move.promo)
    : piece;
  if (move.castle) {
    const kingside = move.castle === "K" || move.castle === "k";
    const rookFrom = drillSqIndex(kingside ? 7 : 0, move.fromR);
    const rookTo = drillSqIndex(kingside ? 5 : 3, move.fromR);
    next[rookTo] = next[rookFrom];
    next[rookFrom] = null;
  }
  return next;
}

function drillLegalPosition(fen) {
  const { board, turn, castling, ep } = drillParseFen(fen);
  const whiteTurn = turn === "w";
  const pseudo = [];
  const push = (fromF, fromR, toF, toR, extra) => {
    if (toF < 0 || toF > 7 || toR < 1 || toR > 8) return;
    pseudo.push(
      Object.assign({ fromF, fromR, toF, toR }, extra || {})
    );
  };
  const at = (f, r) => (f >= 0 && f < 8 && r >= 1 && r <= 8 ? board[drillSqIndex(f, r)] : null);
  const own = (p) => p && drillPieceColor(p) === turn;
  const enemy = (p) => p && drillPieceColor(p) !== turn;
  const pawnDir = whiteTurn ? 1 : -1;
  const startRank = whiteTurn ? 2 : 7;
  const promoRank = whiteTurn ? 8 : 1;
  const pushPawn = (fromF, fromR, toF, toR, extra) => {
    if (toR === promoRank) {
      for (const promo of ["q", "r", "b", "n"]) {
        push(fromF, fromR, toF, toR, Object.assign({ promo }, extra || {}));
      }
    } else {
      push(fromF, fromR, toF, toR, extra);
    }
  };

  for (let r = 1; r <= 8; r++) {
    for (let f = 0; f < 8; f++) {
      const piece = at(f, r);
      if (!own(piece)) continue;
      const type = piece.toLowerCase();
      if (type === "p") {
        const oneR = r + pawnDir;
        if (!at(f, oneR)) {
          pushPawn(f, r, f, oneR);
          const twoR = r + 2 * pawnDir;
          if (r === startRank && !at(f, twoR)) push(f, r, f, twoR);
        }
        for (const df of [-1, 1]) {
          const tf = f + df;
          const tr = r + pawnDir;
          if (tf < 0 || tf > 7 || tr < 1 || tr > 8) continue;
          const target = at(tf, tr);
          if (enemy(target)) pushPawn(f, r, tf, tr);
          else if (!target && ep === drillSqKey(tf, tr)) {
            const captured = at(tf, r);
            if (captured && captured.toLowerCase() === "p" && enemy(captured)) {
              push(f, r, tf, tr, { epCapture: true });
            }
          }
        }
      } else if (type === "n") {
        for (const [df, dr] of [[1, 2], [2, 1], [2, -1], [1, -2], [-1, -2], [-2, -1], [-2, 1], [-1, 2]]) {
          if (!own(at(f + df, r + dr))) push(f, r, f + df, r + dr);
        }
      } else if (type === "k") {
        for (let df = -1; df <= 1; df++) {
          for (let dr = -1; dr <= 1; dr++) {
            if ((df || dr) && !own(at(f + df, r + dr))) push(f, r, f + df, r + dr);
          }
        }
      } else {
        const dirs = [];
        if (type !== "r") dirs.push([1, 1], [1, -1], [-1, 1], [-1, -1]);
        if (type !== "b") dirs.push([1, 0], [-1, 0], [0, 1], [0, -1]);
        for (const [df, dr] of dirs) {
          let tf = f + df;
          let tr = r + dr;
          while (tf >= 0 && tf < 8 && tr >= 1 && tr <= 8) {
            const target = at(tf, tr);
            if (!target) push(f, r, tf, tr);
            else {
              if (enemy(target)) push(f, r, tf, tr);
              break;
            }
            tf += df;
            tr += dr;
          }
        }
      }
    }
  }

  /* рокировка: права из FEN, клетки между пустые, король не под шахом
     и не проходит через атакованную клетку */
  const castleRank = whiteTurn ? 1 : 8;
  const kingChar = whiteTurn ? "K" : "k";
  const rookChar = whiteTurn ? "R" : "r";
  const byWhite = !whiteTurn;
  const tryCastle = (right, rookF, kingToF, emptyFs, safeFs) => {
    if (!castling.has(right)) return;
    if (at(4, castleRank) !== kingChar || at(rookF, castleRank) !== rookChar) return;
    if (!emptyFs.every((ff) => !at(ff, castleRank))) return;
    if (!safeFs.every((ff) => !drillAttacked(board, ff, castleRank, byWhite))) return;
    push(4, castleRank, kingToF, castleRank, { castle: right });
  };
  if (whiteTurn) {
    tryCastle("K", 7, 6, [5, 6], [4, 5, 6]);
    tryCastle("Q", 0, 2, [3, 2, 1], [4, 3, 2]);
  } else {
    tryCastle("k", 7, 6, [5, 6], [4, 5, 6]);
    tryCastle("q", 0, 2, [3, 2, 1], [4, 3, 2]);
  }

  const kingPos = drillFindKing(board, whiteTurn);
  const inCheck = kingPos ? drillAttacked(board, kingPos.f, kingPos.r, byWhite) : false;
  const legal = [];
  for (const move of pseudo) {
    const next = drillApplyOnBoard(board, move);
    const k = drillFindKing(next, whiteTurn);
    if (k && drillAttacked(next, k.f, k.r, byWhite)) continue;
    legal.push(
      drillSqKey(move.fromF, move.fromR) +
        drillSqKey(move.toF, move.toR) +
        (move.promo || "")
    );
  }
  return { legal, turn: whiteTurn ? "white" : "black", inCheck };
}

function drillPlural(n, one, few, many) {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
  return many;
}

function drillFormatMinutes(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "0";
  return Number.isInteger(n) ? String(n) : String(n).replace(".", ",");
}

function drillFormatDate(value) {
  const m = String(value || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return String(value || "");
  const months = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
  ];
  const month = Number(m[2]);
  if (month < 1 || month > 12) return String(value);
  return `${Number(m[3])} ${months[month - 1]} ${m[1]}`;
}

function drillTurnOfFen(fen) {
  return String(fen || "").split(/\s+/)[1] === "b" ? "black" : "white";
}

function clearDrillTimer() {
  if (drillNextTimer != null) {
    clearTimeout(drillNextTimer);
    drillNextTimer = null;
  }
}

function showDrillError(message) {
  const el = $("drill-error");
  if (!el) return;
  el.textContent = message || "";
  el.hidden = !message;
}

function setDrillProgress(current, total, answered) {
  const box = $("drill-progress");
  if (!box) return;
  const tot = Math.max(0, Number(total) || 0);
  const cur = Math.min(Math.max(0, Number(current) || 0), tot);
  const done = Math.min(tot, Math.max(0, Number(answered) || 0));
  box.hidden = tot === 0;
  const label = $("drill-progress-label");
  if (label) label.textContent = tot ? `${cur} из ${tot}` : "0 из 0";
  const bar = $("drill-progress-bar");
  if (bar) {
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", String(tot));
    bar.setAttribute("aria-valuenow", String(done));
  }
  const fill = $("drill-progress-fill");
  if (fill) fill.style.transform = `scaleX(${tot ? done / tot : 0})`;
}

function renderDrillPlanHeader(plan) {
  const p = plan || {};
  const cards = Array.isArray(p.cards) ? p.cards : [];
  const count = Number(p.count ?? cards.length) || 0;
  const newCount = Number(p.new_count ?? cards.filter((c) => c && c.is_new).length) || 0;
  const planEl = $("drill-plan");
  if (planEl) {
    planEl.textContent = count > 0
      ? `На сегодня ${count} ${drillPlural(count, "карточка", "карточки", "карточек")} (~${drillFormatMinutes(p.estimate_minutes)} мин), из них новых ${newCount}.`
      : p.next_due
        ? `На сегодня всё; ближайшее повторение — ${drillFormatDate(p.next_due)}.`
        : "На сегодня всё; ближайших повторений пока нет.";
  }
  const weaknessEl = $("drill-weakness");
  const weakness = summaryTextOf(p.weakness);
  if (weaknessEl) {
    weaknessEl.textContent = weakness ? `Слабое место: ${weakness}` : "";
    weaknessEl.hidden = !weakness;
  }
  const streakEl = $("drill-streak");
  const streak = Number(p.streak_days) || 0;
  if (streakEl) {
    streakEl.textContent = streak > 0
      ? `Серия: ${streak} ${drillPlural(streak, "день", "дня", "дней")}`
      : "";
    streakEl.hidden = streak <= 0;
  }
  const phraseEl = $("drill-phrase");
  const phrase = summaryTextOf(p.phrase);
  if (phraseEl) {
    phraseEl.textContent = phrase;
    phraseEl.hidden = !phrase;
  }
}

function destroyDrillBoard() {
  clearDrillTimer();
  if (drillCg) {
    try {
      if (typeof drillCg.destroy === "function") drillCg.destroy();
    } catch (e) {}
    drillCg = null;
  }
  const el = $("drill-board");
  if (el) {
    el.innerHTML = "";
    el.className = "board drill-board";
  }
  const promo = $("drill-promo");
  if (promo) {
    promo.hidden = true;
    promo.innerHTML = "";
  }
}

function setDrillBoardCard(card) {
  const pos = drillLegalPosition(card.fen);
  drillLegal = pos.legal;
  drillTurnColor = pos.turn;
  drillCurrentInCheck = pos.inCheck;
  const movable = {
    free: false,
    color: pos.turn,
    dests: destsMap(pos.legal),
    showDests: true,
    events: { after: onDrillMove },
  };
  if (drillCg) {
    drillCg.set({
      fen: card.fen,
      orientation: pos.turn,
      turnColor: pos.turn,
      check: pos.inCheck ? pos.turn : false,
      lastMove: undefined,
      viewOnly: false,
      movable,
    });
    return;
  }
  const el = $("drill-board");
  el.innerHTML = "";
  el.className = "board drill-board";
  drillCg = Chessground(el, {
    fen: card.fen,
    orientation: pos.turn,
    turnColor: pos.turn,
    check: pos.inCheck ? pos.turn : false,
    coordinates: true,
    autoCastle: true,
    animation: { enabled: true, duration: 200 },
    highlight: { lastMove: true, check: true },
    draggable: { enabled: true, showGhost: true },
    selectable: { enabled: true },
    disableContextMenu: true,
    trustAllEvents: true,
    premovable: { enabled: false },
    drawable: { enabled: false, visible: false },
    movable,
  });
}

function restoreDrillCard() {
  if (!drillCg || !drillCurrentCard) return;
  drillCg.set({
    fen: drillCurrentCard.fen,
    turnColor: drillTurnColor,
    check: drillCurrentInCheck ? drillTurnColor : false,
    lastMove: undefined,
    viewOnly: false,
    movable: {
      free: false,
      color: drillTurnColor,
      dests: destsMap(drillLegal),
      showDests: true,
      events: { after: onDrillMove },
    },
  });
}

function cancelDrillPromotion() {
  const promo = $("drill-promo");
  if (!promo || promo.hidden) return;
  promo.hidden = true;
  promo.innerHTML = "";
  restoreDrillCard();
  const closeBtn = $("drill-close");
  if (closeBtn) closeBtn.focus({ preventScroll: true });
}

function askDrillPromotion(base) {
  const promo = $("drill-promo");
  if (!promo) return;
  const color = drillTurnColor === "white" ? "w" : "b";
  promo.innerHTML =
    '<div class="drill-promo-panel"><div class="drill-promo-choices">' +
    ["q", "r", "b", "n"]
      .map(
        (p) =>
          `<button type="button" data-p="${p}" aria-label="Превратить в ${PROMO_NAME[p]}" title="Превратить в ${PROMO_NAME[p]}" style="background-image:url('${pieceUrl(`${color}${p.toUpperCase()}`)}')"></button>`
      )
      .join("") +
    '</div><button type="button" class="cancel" aria-label="Отменить превращение">Отмена</button></div>';
  promo.hidden = false;
  promo.querySelectorAll("button[data-p]").forEach((b) => {
    b.onclick = () => {
      promo.hidden = true;
      promo.innerHTML = "";
      submitDrillMove(base + b.dataset.p);
    };
  });
  const cancel = promo.querySelector(".cancel");
  if (cancel) cancel.onclick = cancelDrillPromotion;
  const first = promo.querySelector("button[data-p]");
  if (first) first.focus();
}

function onDrillMove(orig, dest) {
  if (!drillOpen || drillBusy || drillDone || !drillCurrentCard) return;
  const base = orig + dest;
  const promos = drillLegal.filter((u) => u.length === 5 && u.startsWith(base));
  if (promos.length) {
    askDrillPromotion(base);
    return;
  }
  submitDrillMove(base);
}

async function submitDrillMove(uci) {
  const card = drillCurrentCard;
  if (!card || drillBusy) return;
  const seq = drillSeq;
  drillBusy = true;
  clearDrillTimer();
  showDrillError("");
  if (drillCg) {
    drillCg.set({
      lastMove: [uci.slice(0, 2), uci.slice(2, 4)],
      movable: { color: undefined, dests: new Map() },
    });
  }
  try {
    const r = await api("/api/drill/answer", { id: card.id, uci });
    if (seq !== drillSeq || !drillOpen) return;
    drillBusy = false;
    drillDone = true;
    drillAnswered++;
    if (r.correct) drillCorrect++;
    const resultEl = $("drill-result");
    const titleEl = $("drill-result-title");
    const textEl = $("drill-result-text");
    if (resultEl) {
      resultEl.className = "drill-result " + (r.correct ? "correct" : "wrong");
      resultEl.hidden = false;
    }
    if (titleEl) titleEl.textContent = r.correct ? "Верно" : "Неверно";
    if (textEl) {
      textEl.textContent =
        r.text ||
        (r.correct
          ? `Точно: ${r.best_san || ""}.`
          : `Ты сыграл ${r.played_san || uci}, а сильнее было ${r.best_san || ""}.`);
    }
    setDrillProgress(drillIndex + 1, drillCards.length, drillAnswered);
    const nextBtn = $("drill-next");
    if (nextBtn) nextBtn.hidden = false;
    drillNextTimer = setTimeout(() => {
      drillNextTimer = null;
      if (drillOpen && seq === drillSeq && drillDone && !drillBusy) advanceDrill();
    }, DRILL_AUTO_NEXT_MS);
  } catch (err) {
    if (seq !== drillSeq || !drillOpen) return;
    drillBusy = false;
    drillDone = false;
    restoreDrillCard();
    showDrillError(`Не получилось: ${err.message} Попробуй другой ход.`);
  }
}

function showDrillCard(index) {
  const card = drillCards[index];
  if (!card) return;
  drillIndex = index;
  drillDone = false;
  drillBusy = false;
  drillCurrentCard = card;
  showDrillError("");
  const promo = $("drill-promo");
  if (promo) {
    promo.hidden = true;
    promo.innerHTML = "";
  }
  const resultEl = $("drill-result");
  if (resultEl) {
    resultEl.hidden = true;
    resultEl.className = "drill-result";
  }
  const titleEl = $("drill-result-title");
  if (titleEl) titleEl.textContent = "";
  const textEl = $("drill-result-text");
  if (textEl) textEl.textContent = "";
  const nextBtn = $("drill-next");
  if (nextBtn) nextBtn.hidden = true;
  const againBtn = $("drill-again");
  if (againBtn) againBtn.hidden = true;
  const summaryEl = $("drill-summary");
  if (summaryEl) summaryEl.hidden = true;
  const emptyEl = $("drill-empty");
  if (emptyEl) emptyEl.hidden = true;
  const gameEl = $("drill-game");
  if (gameEl) gameEl.hidden = false;
  const hintEl = $("drill-hint");
  if (hintEl) {
    const turn = drillTurnOfFen(card.fen);
    hintEl.textContent = `Ход ${turn === "white" ? "белых" : "чёрных"}: сыграй лучший ход.`;
  }
  setDrillBoardCard(card);
  setDrillProgress(index + 1, drillCards.length, index);
}

function finishDrill() {
  clearDrillTimer();
  drillDone = false;
  drillBusy = false;
  drillCurrentCard = null;
  drillLegal = [];
  const gameEl = $("drill-game");
  if (gameEl) gameEl.hidden = true;
  const progressEl = $("drill-progress");
  if (progressEl) progressEl.hidden = true;
  const nextBtn = $("drill-next");
  if (nextBtn) nextBtn.hidden = true;
  const summaryEl = $("drill-summary");
  if (summaryEl) summaryEl.hidden = false;
  const summaryText = $("drill-summary-text");
  if (summaryText) summaryText.textContent = `Верно ${drillCorrect} из ${drillAnswered}`;
  const againBtn = $("drill-again");
  if (againBtn) {
    againBtn.hidden = false;
    againBtn.focus({ preventScroll: true });
  }
  destroyDrillBoard();
}

function advanceDrill() {
  if (!drillOpen || drillBusy || !drillDone) return;
  clearDrillTimer();
  if (drillIndex + 1 < drillCards.length) showDrillCard(drillIndex + 1);
  else finishDrill();
}

function startDrillSession() {
  drillIndex = 0;
  drillCorrect = 0;
  drillAnswered = 0;
  drillDone = false;
  drillBusy = false;
  drillCurrentCard = null;
  drillLegal = [];
  clearDrillTimer();
  showDrillError("");
  const summaryEl = $("drill-summary");
  if (summaryEl) summaryEl.hidden = true;
  const nextBtn = $("drill-next");
  if (nextBtn) nextBtn.hidden = true;
  const againBtn = $("drill-again");
  if (againBtn) againBtn.hidden = true;
  if (!drillCards.length) {
    const gameEl = $("drill-game");
    if (gameEl) gameEl.hidden = true;
    const progressEl = $("drill-progress");
    if (progressEl) progressEl.hidden = true;
    const emptyText = $("drill-empty-text");
    if (emptyText) {
      emptyText.textContent = drillPlan && drillPlan.next_due
        ? `Ближайшее повторение — ${drillFormatDate(drillPlan.next_due)}.`
        : "Пока нечего повторять: сыграй партию и разбери её — ошибки появятся здесь.";
    }
    const emptyEl = $("drill-empty");
    if (emptyEl) emptyEl.hidden = false;
    return;
  }
  showDrillCard(0);
}

async function loadDrillPlan() {
  const seq = drillSeq;
  const planEl = $("drill-plan");
  if (planEl) planEl.textContent = "Загружаю план…";
  ["drill-weakness", "drill-streak", "drill-phrase"].forEach((id) => {
    const el = $(id);
    if (el) {
      el.textContent = "";
      el.hidden = true;
    }
  });
  ["drill-progress", "drill-empty", "drill-game", "drill-summary"].forEach((id) => {
    const el = $(id);
    if (el) el.hidden = true;
  });
  ["drill-next", "drill-again"].forEach((id) => {
    const el = $(id);
    if (el) el.hidden = true;
  });
  showDrillError("");
  clearDrillTimer();
  try {
    const plan = await api("/api/drill/plan");
    if (seq !== drillSeq || !drillOpen) return;
    drillPlan = plan;
    drillCards = Array.isArray(plan.cards) ? plan.cards : [];
    renderDrillPlanHeader(plan);
    startDrillSession();
  } catch (err) {
    if (seq !== drillSeq || !drillOpen) return;
    drillCards = [];
    drillPlan = null;
    if (planEl) planEl.textContent = "Не удалось загрузить план.";
    showDrillError("Тренажёр не открылся: " + err.message);
  }
}

function setModalBackgroundInert(on) {
  [document.querySelector("header.topbar"), document.querySelector("main.app")].forEach((el) => {
    if (!el) return;
    try {
      if (on) el.setAttribute("inert", "");
      else el.removeAttribute("inert");
    } catch (e) {}
  });
}

async function openDrill(trigger) {
  if (drillOpen) return;
  drillOpen = true;
  drillSeq++;
  drillReturnFocus = trigger || document.activeElement || null;
  drillIndex = 0;
  drillCorrect = 0;
  drillAnswered = 0;
  drillBusy = false;
  drillDone = false;
  drillCurrentCard = null;
  drillLegal = [];
  const overlay = $("drill-overlay");
  if (overlay) overlay.hidden = false;
  const closeBtn = $("drill-close");
  if (closeBtn) closeBtn.focus({ preventScroll: true });
  setModalBackgroundInert(true);
  await loadDrillPlan();
}

function closeDrill() {
  if (!drillOpen) return;
  drillOpen = false;
  drillSeq++;
  clearDrillTimer();
  destroyDrillBoard();
  const overlay = $("drill-overlay");
  if (overlay) overlay.hidden = true;
  setModalBackgroundInert(false);
  drillCards = [];
  drillPlan = null;
  drillCurrentCard = null;
  drillLegal = [];
  drillIndex = 0;
  drillCorrect = 0;
  drillAnswered = 0;
  drillBusy = false;
  drillDone = false;
  const target =
    drillReturnFocus && document.contains(drillReturnFocus)
      ? drillReturnFocus
      : $("btn-drill");
  drillReturnFocus = null;
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

function drillFocusableElements() {
  const modal = $("drill-modal");
  if (!modal) return [];
  return Array.from(
    modal.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )
  ).filter((el) => el.getClientRects().length > 0);
}

const drillOverlayEl = $("drill-overlay");
if (drillOverlayEl) {
  drillOverlayEl.addEventListener("keydown", (e) => {
    if (!drillOpen) return;
    if (e.key === "Escape") {
      e.preventDefault();
      const promo = $("drill-promo");
      if (promo && !promo.hidden) cancelDrillPromotion();
      else closeDrill();
      return;
    }
    if (e.key !== "Tab") return;
    const items = drillFocusableElements();
    if (!items.length) {
      e.preventDefault();
      return;
    }
    const modal = $("drill-modal");
    const first = items[0];
    const last = items[items.length - 1];
    if (!modal || !modal.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  });
  drillOverlayEl.addEventListener("click", (e) => {
    if (e.target === drillOverlayEl) closeDrill();
  });
}

const btnDrill = $("btn-drill");
if (btnDrill) {
  btnDrill.addEventListener("click", () => {
    openDrill(btnDrill);
  });
}
const drillCloseBtn = $("drill-close");
if (drillCloseBtn) drillCloseBtn.addEventListener("click", closeDrill);
const drillCloseBtn2 = $("drill-close-btn");
if (drillCloseBtn2) drillCloseBtn2.addEventListener("click", closeDrill);
const drillNextBtn = $("drill-next");
if (drillNextBtn) drillNextBtn.addEventListener("click", advanceDrill);
const drillAgainBtn = $("drill-again");
if (drillAgainBtn) {
  drillAgainBtn.addEventListener("click", () => {
    clearDrillTimer();
    loadDrillPlan();
  });
}
["drill-result", "drill-next"].forEach((id) => {
  const el = $(id);
  if (el) {
    el.addEventListener("pointerenter", clearDrillTimer);
    el.addEventListener("focusin", clearDrillTimer);
  }
});

/* --------------------------------------------------------------- уроки */
/* Микро-уроки по мотивам своих ошибок (coach/lessons.py): сервер отдаёт
   группы «вилка / связка / рентген …» с позициями, вопросом и подсказкой.
   Урок — одна позиция, один ход, проверка на /api/lessons/check. В отличие
   от тренажёра интервалы SM-2 не меняются: это разбор темы, а не повторение.
   Доска — третий экземпляр Chessground; легальные ходы считает тот же
   drillLegalPosition; модалка устроена как у тренажёра: role="dialog",
   фокус внутрь, Tab-цикл, Escape, inert-фон, возврат фокуса на #btn-lessons. */
const LESSONS_AUTO_NEXT_MS = 1600;

let lessonsCg = null;
let lessonsOpen = false;
let lessonsSeq = 0;
let lessonsData = null;
let lessonsGroups = [];
let lessonsFilter = "";
let lessonsCards = [];
let lessonsIndex = 0;
let lessonsCorrect = 0;
let lessonsAnswered = 0;
let lessonsBusy = false;
let lessonsDone = false;
let lessonsCard = null;
let lessonsLegal = [];
let lessonsTurnColor = "white";
let lessonsCurrentInCheck = false;
let lessonsNextTimer = null;
let lessonsReturnFocus = null;

function showLessonsError(message) {
  const el = $("lessons-error");
  if (!el) return;
  el.textContent = message || "";
  el.hidden = !message;
}

function clearLessonsTimer() {
  if (lessonsNextTimer != null) {
    clearTimeout(lessonsNextTimer);
    lessonsNextTimer = null;
  }
}

function lessonsPluralPositions(count) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  if (mod100 >= 11 && mod100 <= 14) return "позиций";
  if (mod10 === 1) return "позиция";
  if (mod10 >= 2 && mod10 <= 4) return "позиции";
  return "позиций";
}

function setLessonsProgress(current, total, answered) {
  const box = $("lessons-progress");
  if (!box) return;
  const tot = Math.max(0, Number(total) || 0);
  const cur = Math.min(Math.max(0, Number(current) || 0), tot);
  const done = Math.min(tot, Math.max(0, Number(answered) || 0));
  box.hidden = tot === 0;
  const label = $("lessons-progress-label");
  if (label) label.textContent = tot ? `${cur} из ${tot}` : "0 из 0";
  const bar = $("lessons-progress-bar");
  if (bar) {
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", String(tot));
    bar.setAttribute("aria-valuenow", String(done));
  }
  const fill = $("lessons-progress-fill");
  if (fill) fill.style.transform = `scaleX(${tot ? done / tot : 0})`;
}

function lessonsChipLabel(group) {
  const motif = String((group && group.motif) || "");
  return motif ? motif.charAt(0).toUpperCase() + motif.slice(1) : String((group && group.title) || "Тема");
}

function renderLessonsHeader(data) {
  const p = data || {};
  const groups = Array.isArray(p.lessons) ? p.lessons : [];
  const shown = Number(p.shown) || 0;
  const total = Number(p.total) || 0;
  const planEl = $("lessons-plan");
  if (planEl) {
    if (!groups.length) {
      planEl.textContent = "Пока нет уроков: разбери партию — тренер найдёт мотивы твоих ошибок.";
    } else {
      const base = typeof p.summary === "string" ? p.summary.trim().replace(/\.\s*$/, "") : "";
      if (shown < total) {
        planEl.textContent =
          `${base ? base + ". " : ""}Показано ${shown} из ${total} ${lessonsPluralPositions(total)}.`;
      } else {
        planEl.textContent = base ? `${base}.` : "";
      }
    }
  }
  const motifsEl = $("lessons-motifs");
  if (!motifsEl) return;
  if (!groups.length) {
    motifsEl.innerHTML = "";
    motifsEl.hidden = true;
    return;
  }
  const allCount = groups.reduce((n, g) => n + (Number(g.count) || 0), 0);
  const chips =
    `<button type="button" class="lessons-motif${lessonsFilter === "" ? " active" : ""}" data-motif="" aria-pressed="${lessonsFilter === ""}">Все<span>${allCount}</span></button>` +
    groups
      .map((g) => {
        const motif = String(g.motif || "");
        const active = lessonsFilter === motif;
        return (
          `<button type="button" class="lessons-motif${active ? " active" : ""}" data-motif="${escapeHtml(motif)}" aria-pressed="${active}">` +
          `${escapeHtml(lessonsChipLabel(g))}<span>${Number(g.count) || 0}</span></button>`
        );
      })
      .join("");
  motifsEl.innerHTML = chips;
  motifsEl.hidden = groups.length <= 1;
  motifsEl.querySelectorAll("button[data-motif]").forEach((b) => {
    b.onclick = () => {
      const motif = b.dataset.motif || "";
      if (motif === lessonsFilter) return;
      lessonsFilter = motif;
      renderLessonsHeader(lessonsData);
      startLessonsSession();
    };
  });
}

function lessonCardsForFilter() {
  const out = [];
  for (const g of lessonsGroups) {
    if (lessonsFilter && String(g.motif || "") !== lessonsFilter) continue;
    for (const card of Array.isArray(g.cards) ? g.cards : []) {
      out.push(Object.assign({}, card, { motif: g.motif, groupTitle: g.title || "" }));
    }
  }
  return out;
}

function destroyLessonsBoard() {
  clearLessonsTimer();
  if (lessonsCg) {
    try {
      if (typeof lessonsCg.destroy === "function") lessonsCg.destroy();
    } catch (e) {}
    lessonsCg = null;
  }
  const el = $("lessons-board");
  if (el) {
    el.innerHTML = "";
    el.className = "board drill-board";
  }
  const promo = $("lessons-promo");
  if (promo) {
    promo.hidden = true;
    promo.innerHTML = "";
  }
}

function setLessonsBoardCard(card) {
  const pos = drillLegalPosition(card.fen);
  lessonsLegal = pos.legal;
  lessonsTurnColor = pos.turn;
  lessonsCurrentInCheck = pos.inCheck;
  const movable = {
    free: false,
    color: pos.turn,
    dests: destsMap(pos.legal),
    showDests: true,
    events: { after: onLessonMove },
  };
  if (lessonsCg) {
    lessonsCg.set({
      fen: card.fen,
      orientation: pos.turn,
      turnColor: pos.turn,
      check: pos.inCheck ? pos.turn : false,
      lastMove: undefined,
      viewOnly: false,
      movable,
    });
    return;
  }
  const el = $("lessons-board");
  if (!el) return;
  el.innerHTML = "";
  el.className = "board drill-board";
  lessonsCg = Chessground(el, {
    fen: card.fen,
    orientation: pos.turn,
    turnColor: pos.turn,
    check: pos.inCheck ? pos.turn : false,
    coordinates: true,
    autoCastle: true,
    animation: { enabled: true, duration: 200 },
    highlight: { lastMove: true, check: true },
    draggable: { enabled: true, showGhost: true },
    selectable: { enabled: true },
    disableContextMenu: true,
    trustAllEvents: true,
    premovable: { enabled: false },
    drawable: { enabled: false, visible: false },
    movable,
  });
}

function restoreLessonsCard() {
  if (!lessonsCg || !lessonsCard) return;
  lessonsCg.set({
    fen: lessonsCard.fen,
    turnColor: lessonsTurnColor,
    check: lessonsCurrentInCheck ? lessonsTurnColor : false,
    lastMove: undefined,
    viewOnly: false,
    movable: {
      free: false,
      color: lessonsTurnColor,
      dests: destsMap(lessonsLegal),
      showDests: true,
      events: { after: onLessonMove },
    },
  });
}

function cancelLessonsPromotion() {
  const promo = $("lessons-promo");
  if (!promo || promo.hidden) return;
  promo.hidden = true;
  promo.innerHTML = "";
  restoreLessonsCard();
  const closeBtn = $("lessons-close");
  if (closeBtn) closeBtn.focus({ preventScroll: true });
}

function askLessonsPromotion(base) {
  const promo = $("lessons-promo");
  if (!promo) return;
  const color = lessonsTurnColor === "white" ? "w" : "b";
  promo.innerHTML =
    '<div class="drill-promo-panel"><div class="drill-promo-choices">' +
    ["q", "r", "b", "n"]
      .map(
        (p) =>
          `<button type="button" data-p="${p}" aria-label="Превратить в ${PROMO_NAME[p]}" title="Превратить в ${PROMO_NAME[p]}" style="background-image:url('${pieceUrl(`${color}${p.toUpperCase()}`)}')"></button>`
      )
      .join("") +
    '</div><button type="button" class="cancel" aria-label="Отменить превращение">Отмена</button></div>';
  promo.hidden = false;
  promo.querySelectorAll("button[data-p]").forEach((b) => {
    b.onclick = () => {
      promo.hidden = true;
      promo.innerHTML = "";
      submitLessonMove(base + b.dataset.p);
    };
  });
  const cancel = promo.querySelector(".cancel");
  if (cancel) cancel.onclick = cancelLessonsPromotion;
  const first = promo.querySelector("button[data-p]");
  if (first) first.focus();
}

function onLessonMove(orig, dest) {
  if (!lessonsOpen || lessonsBusy || lessonsDone || !lessonsCard) return;
  const base = orig + dest;
  const promos = lessonsLegal.filter((u) => u.length === 5 && u.startsWith(base));
  if (promos.length) {
    askLessonsPromotion(base);
    return;
  }
  submitLessonMove(base);
}

async function submitLessonMove(uci) {
  const card = lessonsCard;
  if (!card || lessonsBusy) return;
  const seq = lessonsSeq;
  lessonsBusy = true;
  clearLessonsTimer();
  showLessonsError("");
  if (lessonsCg) {
    lessonsCg.set({
      lastMove: [uci.slice(0, 2), uci.slice(2, 4)],
      movable: { color: undefined, dests: new Map() },
    });
  }
  try {
    const r = await api("/api/lessons/check", {
      fen: card.fen,
      best_san: card.best_san,
      uci,
    });
    if (seq !== lessonsSeq || !lessonsOpen) return;
    lessonsBusy = false;
    lessonsDone = true;
    lessonsAnswered++;
    if (r.correct) lessonsCorrect++;
    const resultEl = $("lessons-result");
    const titleEl = $("lessons-result-title");
    const textEl = $("lessons-result-text");
    if (resultEl) {
      resultEl.className = "drill-result " + (r.correct ? "correct" : "wrong");
      resultEl.hidden = false;
    }
    if (titleEl) titleEl.textContent = r.correct ? "Верно" : "Неверно";
    if (textEl) {
      textEl.textContent =
        r.text ||
        (r.correct
          ? `Точно: ${card.best_san || ""}.`
          : `Ты сыграл ${r.played_san || uci}, а здесь работает ${card.best_san || ""}.`);
    }
    const hintBtn = $("lessons-hint-btn");
    if (hintBtn) hintBtn.disabled = true;
    setLessonsProgress(lessonsIndex + 1, lessonsCards.length, lessonsAnswered);
    const nextBtn = $("lessons-next");
    if (nextBtn) nextBtn.hidden = false;
    lessonsNextTimer = setTimeout(() => {
      lessonsNextTimer = null;
      if (lessonsOpen && seq === lessonsSeq && lessonsDone && !lessonsBusy) advanceLesson();
    }, LESSONS_AUTO_NEXT_MS);
  } catch (err) {
    if (seq !== lessonsSeq || !lessonsOpen) return;
    lessonsBusy = false;
    lessonsDone = false;
    restoreLessonsCard();
    showLessonsError(`Не получилось: ${err.message} Попробуй другой ход.`);
  }
}

function showLessonsCard(index) {
  const card = lessonsCards[index];
  if (!card) return;
  clearLessonsTimer();
  lessonsIndex = index;
  lessonsDone = false;
  lessonsBusy = false;
  lessonsCard = card;
  showLessonsError("");
  const promo = $("lessons-promo");
  if (promo) {
    promo.hidden = true;
    promo.innerHTML = "";
  }
  const resultEl = $("lessons-result");
  if (resultEl) {
    resultEl.hidden = true;
    resultEl.className = "drill-result";
  }
  const titleEl = $("lessons-result-title");
  if (titleEl) titleEl.textContent = "";
  const textEl = $("lessons-result-text");
  if (textEl) textEl.textContent = "";
  const nextBtn = $("lessons-next");
  if (nextBtn) nextBtn.hidden = true;
  const againBtn = $("lessons-again");
  if (againBtn) againBtn.hidden = true;
  const summaryEl = $("lessons-summary");
  if (summaryEl) summaryEl.hidden = true;
  const emptyEl = $("lessons-empty");
  if (emptyEl) emptyEl.hidden = true;
  const gameEl = $("lessons-game");
  if (gameEl) gameEl.hidden = false;
  const topicEl = $("lessons-topic");
  if (topicEl) {
    const topic = card.groupTitle || "";
    topicEl.textContent = topic;
    topicEl.hidden = !topic;
  }
  const promptEl = $("lessons-prompt");
  if (promptEl) promptEl.textContent = card.prompt || "Найди лучший ход.";
  const hintEl = $("lessons-hint");
  if (hintEl) {
    hintEl.textContent = card.hint || "";
    hintEl.hidden = true;
  }
  const hintBtn = $("lessons-hint-btn");
  if (hintBtn) {
    hintBtn.disabled = !card.hint;
    hintBtn.hidden = !card.hint;
  }
  setLessonsBoardCard(card);
  setLessonsProgress(index + 1, lessonsCards.length, index);
}

function finishLessons() {
  clearLessonsTimer();
  lessonsDone = false;
  lessonsBusy = false;
  lessonsCard = null;
  lessonsLegal = [];
  const gameEl = $("lessons-game");
  if (gameEl) gameEl.hidden = true;
  const progressEl = $("lessons-progress");
  if (progressEl) progressEl.hidden = true;
  const nextBtn = $("lessons-next");
  if (nextBtn) nextBtn.hidden = true;
  const summaryEl = $("lessons-summary");
  if (summaryEl) summaryEl.hidden = false;
  const summaryTitle = $("lessons-summary-title");
  if (summaryTitle) summaryTitle.textContent = "Уроки пройдены";
  const summaryText = $("lessons-summary-text");
  if (summaryText) summaryText.textContent = `Верно ${lessonsCorrect} из ${lessonsAnswered}`;
  const againBtn = $("lessons-again");
  if (againBtn) {
    againBtn.hidden = false;
    againBtn.focus({ preventScroll: true });
  }
  destroyLessonsBoard();
}

function advanceLesson() {
  if (!lessonsOpen || lessonsBusy || !lessonsDone) return;
  clearLessonsTimer();
  if (lessonsIndex + 1 < lessonsCards.length) showLessonsCard(lessonsIndex + 1);
  else finishLessons();
}

function startLessonsSession() {
  clearLessonsTimer();
  lessonsCards = lessonCardsForFilter();
  lessonsIndex = 0;
  lessonsCorrect = 0;
  lessonsAnswered = 0;
  lessonsBusy = false;
  lessonsDone = false;
  lessonsCard = null;
  lessonsLegal = [];
  showLessonsError("");
  const summaryEl = $("lessons-summary");
  if (summaryEl) summaryEl.hidden = true;
  const nextBtn = $("lessons-next");
  if (nextBtn) nextBtn.hidden = true;
  const againBtn = $("lessons-again");
  if (againBtn) againBtn.hidden = true;
  const topicEl = $("lessons-topic");
  if (topicEl) {
    topicEl.textContent = "";
    topicEl.hidden = true;
  }
  if (!lessonsCards.length) {
    const gameEl = $("lessons-game");
    if (gameEl) gameEl.hidden = true;
    const progressEl = $("lessons-progress");
    if (progressEl) progressEl.hidden = true;
    const emptyText = $("lessons-empty-text");
    if (emptyText) {
      emptyText.textContent =
        lessonsData && Number(lessonsData.total) > 0
          ? "В этой теме пока нет позиций."
          : "Пока нет уроков: разбери партию — тренер найдёт мотивы твоих ошибок.";
    }
    const emptyEl = $("lessons-empty");
    if (emptyEl) emptyEl.hidden = false;
    destroyLessonsBoard();
    return;
  }
  showLessonsCard(0);
}

async function loadLessons() {
  const seq = lessonsSeq;
  const planEl = $("lessons-plan");
  if (planEl) planEl.textContent = "Загружаю уроки…";
  ["lessons-topic", "lessons-motifs", "lessons-progress", "lessons-empty", "lessons-game", "lessons-summary", "lessons-next", "lessons-again"].forEach((id) => {
    const el = $(id);
    if (el) el.hidden = true;
  });
  showLessonsError("");
  clearLessonsTimer();
  destroyLessonsBoard();
  try {
    const data = await api("/api/lessons?limit=12");
    if (seq !== lessonsSeq || !lessonsOpen) return;
    lessonsData = data || null;
    lessonsGroups = Array.isArray(data && data.lessons) ? data.lessons : [];
    lessonsFilter = "";
    renderLessonsHeader(lessonsData);
    startLessonsSession();
  } catch (err) {
    if (seq !== lessonsSeq || !lessonsOpen) return;
    lessonsData = null;
    lessonsGroups = [];
    lessonsCards = [];
    if (planEl) planEl.textContent = "Не удалось загрузить уроки.";
    showLessonsError("Уроки не открылись: " + err.message);
  }
}

async function openLessons(trigger) {
  if (lessonsOpen) return;
  lessonsOpen = true;
  lessonsSeq++;
  lessonsReturnFocus = trigger || document.activeElement || null;
  lessonsData = null;
  lessonsGroups = [];
  lessonsFilter = "";
  lessonsCards = [];
  lessonsIndex = 0;
  lessonsCorrect = 0;
  lessonsAnswered = 0;
  lessonsBusy = false;
  lessonsDone = false;
  lessonsCard = null;
  lessonsLegal = [];
  const overlay = $("lessons-overlay");
  if (overlay) overlay.hidden = false;
  const closeBtn = $("lessons-close");
  if (closeBtn) closeBtn.focus({ preventScroll: true });
  setModalBackgroundInert(true);
  await loadLessons();
}

function closeLessons() {
  if (!lessonsOpen) return;
  lessonsOpen = false;
  lessonsSeq++;
  clearLessonsTimer();
  destroyLessonsBoard();
  const overlay = $("lessons-overlay");
  if (overlay) overlay.hidden = true;
  setModalBackgroundInert(false);
  lessonsData = null;
  lessonsGroups = [];
  lessonsFilter = "";
  lessonsCards = [];
  lessonsCard = null;
  lessonsLegal = [];
  lessonsIndex = 0;
  lessonsCorrect = 0;
  lessonsAnswered = 0;
  lessonsBusy = false;
  lessonsDone = false;
  let target =
    lessonsReturnFocus && document.contains(lessonsReturnFocus)
      ? lessonsReturnFocus
      : $("btn-lessons");
  if (!target || typeof target.getClientRects !== "function" || !target.getClientRects().length) {
    target = $("btn-train");
  }
  lessonsReturnFocus = null;
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

function lessonsFocusableElements() {
  const modal = $("lessons-modal");
  if (!modal) return [];
  return Array.from(
    modal.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )
  ).filter((el) => el.getClientRects().length > 0);
}

const lessonsOverlayEl = $("lessons-overlay");
if (lessonsOverlayEl) {
  lessonsOverlayEl.addEventListener("keydown", (e) => {
    if (!lessonsOpen) return;
    if (e.key === "Escape") {
      e.preventDefault();
      const promo = $("lessons-promo");
      if (promo && !promo.hidden) cancelLessonsPromotion();
      else closeLessons();
      return;
    }
    if (e.key !== "Tab") return;
    const items = lessonsFocusableElements();
    if (!items.length) {
      e.preventDefault();
      return;
    }
    const modal = $("lessons-modal");
    const first = items[0];
    const last = items[items.length - 1];
    if (!modal || !modal.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  });
  lessonsOverlayEl.addEventListener("click", (e) => {
    if (e.target === lessonsOverlayEl) closeLessons();
  });
}

const btnLessons = $("btn-lessons");
if (btnLessons) {
  btnLessons.addEventListener("click", () => {
    openLessons(btnLessons);
  });
}
const lessonsCloseBtn = $("lessons-close");
if (lessonsCloseBtn) lessonsCloseBtn.addEventListener("click", closeLessons);
const lessonsCloseBtn2 = $("lessons-close-btn");
if (lessonsCloseBtn2) lessonsCloseBtn2.addEventListener("click", closeLessons);
const lessonsNextBtn = $("lessons-next");
if (lessonsNextBtn) lessonsNextBtn.addEventListener("click", advanceLesson);
const lessonsAgainBtn = $("lessons-again");
if (lessonsAgainBtn) {
  lessonsAgainBtn.addEventListener("click", () => {
    clearLessonsTimer();
    loadLessons();
  });
}
const lessonsHintBtn = $("lessons-hint-btn");
if (lessonsHintBtn) {
  lessonsHintBtn.addEventListener("click", () => {
    const hintEl = $("lessons-hint");
    if (!hintEl || !hintEl.textContent) return;
    hintEl.hidden = false;
    lessonsHintBtn.disabled = true;
  });
}
["lessons-result", "lessons-next"].forEach((id) => {
  const el = $(id);
  if (el) {
    el.addEventListener("pointerenter", clearLessonsTimer);
    el.addEventListener("focusin", clearLessonsTimer);
  }
});

/* ---------------------------------------------------------------- курс */
/* Интерактивный курс основ: список уроков → шаг теории или задание на доске.
   Ответы проверяет сервер (/api/course/check), прогресс хранится в SQLite
   через /api/course/progress. Урок без Stockfish и сети (кроме localhost). */
let courseCg = null;
let courseOpen = false;
let courseSeq = 0;
let courseListData = null;
let courseLessons = [];
let courseCurrent = null;
let courseStepIndex = 0;
let courseBusy = false;
let courseAnswered = false;
let courseLegal = [];
let courseTurnColor = "white";
let courseInCheck = false;
let courseNextLessonId = null;
let courseReturnFocus = null;

function showCourseError(message) {
  const el = $("course-error");
  if (!el) return;
  el.textContent = message || "";
  el.hidden = !message;
}

function setCourseNext(label, visible) {
  const btn = $("course-next");
  if (!btn) return;
  btn.hidden = !visible;
  if (visible && label) btn.textContent = label;
}

function setCourseNextLesson(visible) {
  const btn = $("course-next-lesson");
  if (btn) btn.hidden = !visible;
}

function setCourseProgress(current, total) {
  const bar = $("course-progress-bar");
  const fill = $("course-progress-fill");
  const tot = Math.max(1, Number(total) || 1);
  const cur = Math.min(Math.max(1, Number(current) || 1), tot);
  if (bar) {
    bar.setAttribute("aria-valuemin", "1");
    bar.setAttribute("aria-valuemax", String(tot));
    bar.setAttribute("aria-valuenow", String(cur));
  }
  if (fill) fill.style.transform = `scaleX(${cur / tot})`;
}

function coursePlural(n, one, few, many) {
  return drillPlural(n, one, few, many);
}

function renderCourseList(data) {
  const listEl = $("course-list");
  courseListData = data || null;
  courseLessons = data && Array.isArray(data.lessons) ? data.lessons : [];
  const planEl = $("course-plan");
  if (planEl) {
    const summary = data && typeof data.summary === "string" ? data.summary.trim() : "";
    planEl.textContent = summary || "Курс пока пуст.";
  }
  if (!listEl) return;
  if (!courseLessons.length) {
    listEl.innerHTML = "";
    listEl.hidden = true;
    return;
  }
  listEl.innerHTML = courseLessons
    .map((l) => {
      const steps = Number(l.steps_count) || 0;
      const tasks = Number(l.tasks_count) || 0;
      const step = Math.max(0, Math.min(steps, Number(l.step) || 0));
      const pct = Math.max(0, Math.min(100, Number(l.percent) || 0));
      const done = !!l.done;
      const status = done ? "Повторить" : step > 0 ? "Продолжить" : "Начать";
      const statusClass = done || step > 0 ? "course-card-status" : "course-card-status new";
      const meta = [
        l.level || "",
        `${steps} ${coursePlural(steps, "шаг", "шага", "шагов")}`,
        `${tasks} ${coursePlural(tasks, "задание", "задания", "заданий")}`,
      ]
        .filter(Boolean)
        .join(" · ");
      const where = step > 0 && !done ? ` · шаг ${step + 1} из ${steps}` : "";
      return (
        `<button type="button" class="course-card" data-lesson="${escapeHtml(String(l.id || ""))}" data-restart="${done ? "1" : "0"}" aria-label="${escapeHtml(status + ": " + (l.title || ""))}">` +
        '<span class="course-card-main">' +
        `<span class="course-card-title">${escapeHtml(String(l.title || ""))}</span>` +
        `<span class="course-card-sub">${escapeHtml(String(l.subtitle || ""))}</span>` +
        `<span class="course-card-meta">${escapeHtml(meta + where)}</span>` +
        `<span class="course-card-bar" aria-hidden="true"><i style="transform:scaleX(${pct / 100})"></i></span>` +
        "</span>" +
        '<span class="course-card-side">' +
        `<span class="${statusClass}">${status}</span>` +
        `<span class="course-card-pct">${pct}%</span>` +
        "</span>" +
        "</button>"
      );
    })
    .join("");
  listEl.hidden = false;
}

function hideCoursePromo() {
  const promo = $("course-promo");
  if (!promo) return;
  promo.hidden = true;
  promo.innerHTML = "";
}

function destroyCourseBoard() {
  if (courseCg) {
    try {
      if (typeof courseCg.destroy === "function") courseCg.destroy();
    } catch (e) {}
    courseCg = null;
  }
  const el = $("course-board");
  if (el) {
    el.innerHTML = "";
    el.className = "board drill-board";
  }
  hideCoursePromo();
}

function restoreCourseTaskBoard() {
  const step = courseCurrent && courseCurrent.steps ? courseCurrent.steps[courseStepIndex] : null;
  if (!step || step.type !== "task" || !step.fen) return;
  setCourseBoard(step.fen, true);
  const resultEl = $("course-result");
  if (resultEl) resultEl.hidden = true;
}

function setCourseBoard(fen, interactive) {
  const pos = drillLegalPosition(fen);
  courseLegal = interactive ? pos.legal : [];
  courseTurnColor = pos.turn;
  courseInCheck = pos.inCheck;
  const movable = interactive
    ? {
        free: false,
        color: pos.turn,
        dests: destsMap(pos.legal),
        showDests: true,
        events: { after: onCourseMove },
      }
    : {
        free: false,
        color: undefined,
        dests: new Map(),
        showDests: false,
        events: { after: onCourseMove },
      };
  if (courseCg) {
    courseCg.set({
      fen,
      orientation: pos.turn,
      turnColor: pos.turn,
      check: pos.inCheck ? pos.turn : false,
      lastMove: undefined,
      viewOnly: !interactive,
      movable,
    });
    return;
  }
  const el = $("course-board");
  if (!el) return;
  el.innerHTML = "";
  el.className = "board drill-board";
  courseCg = Chessground(el, {
    fen,
    orientation: pos.turn,
    turnColor: pos.turn,
    check: pos.inCheck ? pos.turn : false,
    coordinates: true,
    autoCastle: true,
    animation: { enabled: true, duration: 200 },
    highlight: { lastMove: true, check: true },
    draggable: { enabled: true, showGhost: true },
    selectable: { enabled: true },
    disableContextMenu: true,
    trustAllEvents: true,
    premovable: { enabled: false },
    drawable: { enabled: false, visible: false },
    viewOnly: !interactive,
    movable,
  });
}

function cancelCoursePromotion() {
  const promo = $("course-promo");
  if (!promo || promo.hidden) return;
  hideCoursePromo();
  restoreCourseTaskBoard();
  const closeBtn = $("course-close");
  if (closeBtn) closeBtn.focus({ preventScroll: true });
}

function askCoursePromotion(base) {
  const promo = $("course-promo");
  if (!promo) return;
  const color = courseTurnColor === "white" ? "w" : "b";
  promo.innerHTML =
    '<div class="drill-promo-panel"><div class="drill-promo-choices">' +
    ["q", "r", "b", "n"]
      .map(
        (p) =>
          `<button type="button" data-p="${p}" aria-label="Превратить в ${PROMO_NAME[p]}" title="Превратить в ${PROMO_NAME[p]}" style="background-image:url('${pieceUrl(`${color}${p.toUpperCase()}`)}')"></button>`
      )
      .join("") +
    '</div><button type="button" class="cancel" aria-label="Отменить превращение">Отмена</button></div>';
  promo.hidden = false;
  promo.querySelectorAll("button[data-p]").forEach((b) => {
    b.onclick = () => {
      hideCoursePromo();
      submitCourseMove(base + b.dataset.p);
    };
  });
  const cancel = promo.querySelector(".cancel");
  if (cancel) cancel.onclick = cancelCoursePromotion;
  const first = promo.querySelector("button[data-p]");
  if (first) first.focus();
}

function onCourseMove(orig, dest) {
  const step = courseCurrent && courseCurrent.steps ? courseCurrent.steps[courseStepIndex] : null;
  if (!courseOpen || courseBusy || courseAnswered || !step || step.type !== "task") return;
  if (courseCg && courseCg.state && courseCg.state.viewOnly) return;
  const base = orig + dest;
  const promos = courseLegal.filter((u) => u.length === 5 && u.startsWith(base));
  if (promos.length) {
    askCoursePromotion(base);
    return;
  }
  submitCourseMove(base);
}

async function submitCourseMove(uci) {
  const lesson = courseCurrent;
  const step = lesson && lesson.steps ? lesson.steps[courseStepIndex] : null;
  if (!step || step.type !== "task" || courseBusy || courseAnswered) return;
  const seq = courseSeq;
  courseBusy = true;
  showCourseError("");
  hideCoursePromo();
  if (courseCg) {
    courseCg.set({
      lastMove: [uci.slice(0, 2), uci.slice(2, 4)],
      movable: { color: undefined, dests: new Map() },
    });
  }
  try {
    const r = await api("/api/course/check", {
      lesson_id: lesson.id,
      step_index: courseStepIndex,
      uci,
    });
    if (seq !== courseSeq || !courseOpen) return;
    const resultEl = $("course-result");
    if (r.correct) {
      courseAnswered = true;
      courseBusy = false;
      if (resultEl) {
        resultEl.className = "drill-result correct";
        resultEl.hidden = false;
      }
      const titleEl = $("course-result-title");
      if (titleEl) titleEl.textContent = "Верно";
      const textEl = $("course-result-text");
      if (textEl) textEl.textContent = r.text || `Верно: ${r.best_san || ""}. ${r.explain || ""}`.trim();
      const hintBtn = $("course-hint-btn");
      if (hintBtn) hintBtn.disabled = true;
      if (courseCg) courseCg.set({ movable: { color: undefined, dests: new Map() } });
      const last = !!r.last_step || courseStepIndex >= lesson.steps_count - 1;
      setCourseNext(last ? "Завершить" : "Дальше", true);
      // Сохраняем прогресс сразу, чтобы закрытие окна не потеряло ответ.
      try {
        const saved = await api("/api/course/progress", {
          lesson_id: lesson.id,
          step: courseStepIndex + 1,
        });
        if (seq === courseSeq) courseListData = saved;
      } catch (e) {}
      if (seq !== courseSeq || !courseOpen) return;
      const nextBtn = $("course-next");
      if (nextBtn) nextBtn.focus({ preventScroll: true });
    } else {
      courseBusy = false;
      if (resultEl) {
        resultEl.className = "drill-result wrong";
        resultEl.hidden = false;
      }
      const titleEl = $("course-result-title");
      if (titleEl) titleEl.textContent = "Неверно";
      const textEl = $("course-result-text");
      if (textEl) textEl.textContent = r.text || "Пока не то. Попробуй ещё раз.";
      const hintBtn = $("course-hint-btn");
      if (hintBtn) hintBtn.disabled = true;
      restoreCourseTaskBoard();
      if (resultEl) resultEl.hidden = false;
    }
  } catch (err) {
    if (seq !== courseSeq || !courseOpen) return;
    courseBusy = false;
    courseAnswered = false;
    restoreCourseTaskBoard();
    showCourseError(`Не получилось: ${err.message} Попробуй другой ход.`);
  }
}

function renderCourseStep() {
  const lesson = courseCurrent;
  if (!lesson || !lesson.steps) return;
  const step = lesson.steps[courseStepIndex];
  if (!step) {
    finishCourseLesson();
    return;
  }
  courseAnswered = false;
  courseBusy = false;
  showCourseError("");
  hideCoursePromo();
  const listEl = $("course-list");
  if (listEl) listEl.hidden = true;
  const doneEl = $("course-done");
  if (doneEl) doneEl.hidden = true;
  const lessonEl = $("course-lesson");
  if (lessonEl) lessonEl.hidden = false;
  const total = Math.max(1, Number(lesson.steps_count) || lesson.steps.length);
  const labelEl = $("course-step-label");
  if (labelEl) {
    labelEl.textContent = `${lesson.title || "Урок"} · шаг ${courseStepIndex + 1} из ${total}`;
  }
  setCourseProgress(courseStepIndex + 1, total);
  const titleEl = $("course-step-title");
  if (titleEl) titleEl.textContent = step.title || "";
  const theoryEl = $("course-theory-text");
  const boardWrap = $("course-board-wrap");
  const promptEl = $("course-prompt");
  const toolsEl = $("course-task-tools");
  const hintEl = $("course-hint");
  const resultEl = $("course-result");
  const hintBtn = $("course-hint-btn");
  if (hintEl) {
    hintEl.hidden = true;
    hintEl.textContent = "";
  }
  if (resultEl) {
    resultEl.hidden = true;
    resultEl.className = "drill-result";
  }
  const isTask = step.type === "task";
  if (theoryEl) {
    theoryEl.hidden = isTask;
    theoryEl.textContent = isTask ? "" : step.text || "";
  }
  if (promptEl) {
    promptEl.hidden = !isTask;
    promptEl.textContent = isTask ? step.prompt || "Найди лучший ход." : "";
  }
  if (toolsEl) toolsEl.hidden = !isTask;
  if (hintBtn) {
    hintBtn.disabled = !isTask || !step.hint;
    hintBtn.hidden = !isTask || !step.hint;
  }
  if (boardWrap) boardWrap.hidden = !step.fen;
  if (step.fen) {
    setCourseBoard(step.fen, isTask);
  } else {
    destroyCourseBoard();
  }
  if (isTask) {
    setCourseNext(null, false);
  } else {
    const last = courseStepIndex >= total - 1;
    setCourseNext(last ? "Завершить" : "Дальше", true);
  }
  setCourseNextLesson(false);
}

function finishCourseLesson() {
  destroyCourseBoard();
  courseAnswered = false;
  courseBusy = false;
  const lessonEl = $("course-lesson");
  if (lessonEl) lessonEl.hidden = true;
  const listEl = $("course-list");
  if (listEl) listEl.hidden = true;
  const doneEl = $("course-done");
  if (doneEl) doneEl.hidden = false;
  const titleEl = $("course-done-title");
  if (titleEl) titleEl.textContent = "Урок пройден";
  const lessonTitle = courseCurrent && courseCurrent.title ? courseCurrent.title : "";
  const summary = courseListData && courseListData.summary ? courseListData.summary : "";
  const textEl = $("course-done-text");
  if (textEl) {
    textEl.textContent =
      `Ты прошёл урок «${lessonTitle}».` + (summary ? ` ${summary}.` : "");
  }
  if (courseListData) renderCourseList(courseListData);
  if (listEl) listEl.hidden = true;
  setCourseNext(null, false);
  const lessons = courseListData && Array.isArray(courseListData.lessons) ? courseListData.lessons : [];
  const idx = lessons.findIndex((l) => courseCurrent && l.id === courseCurrent.id);
  let next = idx >= 0 ? lessons.slice(idx + 1).find((l) => !l.done) : null;
  if (!next && courseListData && courseListData.next_lesson) {
    next = lessons.find((l) => l.id === courseListData.next_lesson) || null;
  }
  courseNextLessonId = next ? next.id : null;
  setCourseNextLesson(!!courseNextLessonId);
  const nextLessonBtn = $("course-next-lesson");
  if (nextLessonBtn && courseNextLessonId) nextLessonBtn.focus({ preventScroll: true });
  else {
    const closeBtn = $("course-close");
    if (closeBtn) closeBtn.focus({ preventScroll: true });
  }
}

function showCourseList() {
  destroyCourseBoard();
  courseCurrent = null;
  courseAnswered = false;
  const listEl = $("course-list");
  if (listEl) listEl.hidden = false;
  const lessonEl = $("course-lesson");
  if (lessonEl) lessonEl.hidden = true;
  const doneEl = $("course-done");
  if (doneEl) doneEl.hidden = true;
  setCourseNext(null, false);
  setCourseNextLesson(false);
  showCourseError("");
}

function backToCourseList() {
  if (!courseOpen) return;
  if (courseListData) renderCourseList(courseListData);
  showCourseList();
  const first = document.querySelector("#course-list .course-card");
  const closeBtn = $("course-close");
  if (first) first.focus({ preventScroll: true });
  else if (closeBtn) closeBtn.focus({ preventScroll: true });
}

async function openCourseLesson(lessonId, restart) {
  if (!courseOpen || courseBusy) return;
  const seq = courseSeq;
  courseBusy = true;
  showCourseError("");
  destroyCourseBoard();
  try {
    let lesson = await api(`/api/course/lesson?lesson_id=${encodeURIComponent(lessonId)}`);
    if (seq !== courseSeq || !courseOpen) return;
    if (restart || lesson.done) {
      const saved = await api("/api/course/progress", { lesson_id: lessonId, step: 0 });
      if (seq !== courseSeq || !courseOpen) return;
      courseListData = saved;
      lesson.step = 0;
      lesson.done = false;
    }
    courseCurrent = lesson;
    const total = Math.max(1, Number(lesson.steps_count) || (lesson.steps ? lesson.steps.length : 1));
    courseStepIndex = Math.min(Math.max(0, Number(lesson.step) || 0), total - 1);
    courseBusy = false;
    renderCourseStep();
  } catch (err) {
    if (seq !== courseSeq || !courseOpen) return;
    courseBusy = false;
    showCourseList();
    showCourseError("Урок не открылся: " + err.message);
  }
}

async function advanceCourseStep() {
  const lesson = courseCurrent;
  if (!courseOpen || courseBusy || !lesson || !lesson.steps) return;
  const step = lesson.steps[courseStepIndex];
  if (!step) return;
  if (step.type === "task" && !courseAnswered) return;
  const seq = courseSeq;
  const nextIndex = courseStepIndex + 1;
  if (nextIndex >= lesson.steps_count) {
    finishCourseLesson();
    return;
  }
  courseBusy = true;
  showCourseError("");
  try {
    const saved = await api("/api/course/progress", { lesson_id: lesson.id, step: nextIndex });
    if (seq !== courseSeq || !courseOpen) return;
    courseListData = saved;
    courseStepIndex = nextIndex;
    lesson.step = nextIndex;
    courseBusy = false;
    renderCourseStep();
  } catch (err) {
    if (seq !== courseSeq || !courseOpen) return;
    courseBusy = false;
    showCourseError("Не удалось сохранить прогресс: " + err.message);
  }
}

async function loadCourse() {
  const seq = courseSeq;
  const planEl = $("course-plan");
  if (planEl) planEl.textContent = "Загружаю курс…";
  ["course-list", "course-lesson", "course-done"].forEach((id) => {
    const el = $(id);
    if (el) el.hidden = true;
  });
  setCourseNext(null, false);
  setCourseNextLesson(false);
  showCourseError("");
  destroyCourseBoard();
  try {
    const data = await api("/api/course");
    if (seq !== courseSeq || !courseOpen) return;
    renderCourseList(data);
    showCourseList();
    const first = document.querySelector("#course-list .course-card");
    if (first) first.focus({ preventScroll: true });
  } catch (err) {
    if (seq !== courseSeq || !courseOpen) return;
    courseListData = null;
    courseLessons = [];
    if (planEl) planEl.textContent = "Не удалось загрузить курс.";
    showCourseError("Курс не открылся: " + err.message);
  }
}

async function openCourse(trigger) {
  if (courseOpen) return;
  courseOpen = true;
  courseSeq++;
  courseReturnFocus = trigger || document.activeElement || null;
  courseListData = null;
  courseLessons = [];
  courseCurrent = null;
  courseStepIndex = 0;
  courseBusy = false;
  courseAnswered = false;
  courseLegal = [];
  courseNextLessonId = null;
  const overlay = $("course-overlay");
  if (overlay) overlay.hidden = false;
  const closeBtn = $("course-close");
  if (closeBtn) closeBtn.focus({ preventScroll: true });
  setModalBackgroundInert(true);
  await loadCourse();
}

function closeCourse() {
  if (!courseOpen) return;
  courseOpen = false;
  courseSeq++;
  destroyCourseBoard();
  const overlay = $("course-overlay");
  if (overlay) overlay.hidden = true;
  setModalBackgroundInert(false);
  courseListData = null;
  courseLessons = [];
  courseCurrent = null;
  courseLegal = [];
  courseBusy = false;
  courseAnswered = false;
  courseStepIndex = 0;
  courseNextLessonId = null;
  let target = courseReturnFocus && document.contains(courseReturnFocus) ? courseReturnFocus : null;
  if (!target || typeof target.getClientRects !== "function" || !target.getClientRects().length) {
    target = $("btn-train");
  }
  courseReturnFocus = null;
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

function courseFocusableElements() {
  const modal = $("course-modal");
  if (!modal) return [];
  return Array.from(
    modal.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )
  ).filter((el) => el.getClientRects().length > 0);
}

const courseOverlayEl = $("course-overlay");
if (courseOverlayEl) {
  courseOverlayEl.addEventListener("keydown", (e) => {
    if (!courseOpen) return;
    if (e.key === "Escape") {
      e.preventDefault();
      const promo = $("course-promo");
      if (promo && !promo.hidden) cancelCoursePromotion();
      else closeCourse();
      return;
    }
    if (e.key !== "Tab") return;
    const items = courseFocusableElements();
    if (!items.length) {
      e.preventDefault();
      return;
    }
    const modal = $("course-modal");
    const first = items[0];
    const last = items[items.length - 1];
    if (!modal || !modal.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  });
  courseOverlayEl.addEventListener("click", (e) => {
    if (e.target === courseOverlayEl) closeCourse();
  });
}

const btnCourse = $("btn-course");
if (btnCourse) {
  btnCourse.addEventListener("click", () => {
    openCourse(btnCourse);
  });
}
const courseCloseBtn = $("course-close");
if (courseCloseBtn) courseCloseBtn.addEventListener("click", closeCourse);
const courseCloseBtn2 = $("course-close-btn");
if (courseCloseBtn2) courseCloseBtn2.addEventListener("click", closeCourse);
const courseBackBtn = $("course-back");
if (courseBackBtn) courseBackBtn.addEventListener("click", backToCourseList);
const courseNextBtn = $("course-next");
if (courseNextBtn) courseNextBtn.addEventListener("click", advanceCourseStep);
const courseNextLessonBtn = $("course-next-lesson");
if (courseNextLessonBtn) {
  courseNextLessonBtn.addEventListener("click", () => {
    if (courseNextLessonId) openCourseLesson(courseNextLessonId, false);
  });
}
const courseHintBtn = $("course-hint-btn");
if (courseHintBtn) {
  courseHintBtn.addEventListener("click", () => {
    const step = courseCurrent && courseCurrent.steps ? courseCurrent.steps[courseStepIndex] : null;
    const hintEl = $("course-hint");
    if (!step || !step.hint || !hintEl) return;
    hintEl.textContent = step.hint;
    hintEl.hidden = false;
    courseHintBtn.disabled = true;
  });
}
const courseListEl = $("course-list");
if (courseListEl) {
  courseListEl.addEventListener("click", (e) => {
    const card = e.target && e.target.closest ? e.target.closest(".course-card") : null;
    if (!card) return;
    const id = card.dataset.lesson || "";
    if (!id) return;
    openCourseLesson(id, card.dataset.restart === "1");
  });
}

/* ------------------------------------------------------------ импорт PGN */
/* Партия из PGN живёт на сервере как текущая (imported=true): доска и список
   ходов — как у сыгранной партии, но ходы за неё не принимаются; после
   импорта сразу запускается тот же потоковый разбор /api/review/stream.
   Модалка — по тому же доступному паттерну: role=dialog, aria-modal, фокус
   внутрь, Tab-цикл, Escape, inert-фон, возврат фокуса на #btn-import. */
const IMPORT_EXAMPLE_PGN = [
  '[Event "London 1851"]',
  '[White "Adolf Anderssen"]',
  '[Black "Lionel Kieseritzky"]',
  '[Result "1-0"]',
  "",
  "1. e4 e5 2. f4 exf4 3. Bc4 Qh4+ 4. Kf1 b5 5. Bxb5 Nf6 6. Nf3 Qh6",
  "7. d3 Nh5 8. Nh4 Qg5 9. Nf5 c6 10. g4 Nf6 11. Rg1 cxb5 12. h4 Qg6",
  "13. h5 Qg5 14. Qf3 Ng8 15. Bxf4 Qf6 16. Nc3 Bc5 17. Nd5 Qxb2",
  "18. Bd6 Qxa1+ 19. Ke2 Bxg1 20. e5 Na6 21. Nxg7+ Kd8 22. Qf6+ Nxf6",
  "23. Be7# 1-0",
].join("\n");

let importOpen = false;
let importSeq = 0;
let importBusy = false;
let importReturnFocus = null;
let importSide = "white";

function showImportError(message) {
  const el = $("import-error");
  if (!el) return;
  el.textContent = message || "";
  el.hidden = !message;
}

function setImportBusy(busy) {
  importBusy = !!busy;
  const start = $("import-start");
  if (start) {
    start.disabled = importBusy;
    start.textContent = importBusy ? "Загружаю…" : "Разобрать партию";
  }
  const cancel = $("import-cancel");
  if (cancel) cancel.disabled = importBusy;
}

function setImportSide(side) {
  importSide = side === "black" ? "black" : "white";
  const box = $("import-side");
  if (!box) return;
  box.querySelectorAll("button[data-side]").forEach((b) => {
    const on = b.dataset.side === importSide;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", String(on));
  });
}

function openImport(trigger) {
  if (importOpen || drillOpen || lessonsOpen) return;
  importOpen = true;
  importSeq++;
  importReturnFocus = trigger || document.activeElement || null;
  setImportBusy(false);
  showImportError("");
  const textarea = $("import-pgn");
  if (textarea) textarea.value = "";
  const file = $("import-file");
  if (file) file.value = "";
  setImportSide("white");
  const overlay = $("import-overlay");
  if (overlay) overlay.hidden = false;
  setModalBackgroundInert(true);
  if (textarea) textarea.focus({ preventScroll: true });
  else {
    const closeBtn = $("import-close");
    if (closeBtn) closeBtn.focus({ preventScroll: true });
  }
}

function closeImport() {
  if (!importOpen) return;
  importOpen = false;
  importSeq++;
  setImportBusy(false);
  const overlay = $("import-overlay");
  if (overlay) overlay.hidden = true;
  setModalBackgroundInert(false);
  const target =
    importReturnFocus && document.contains(importReturnFocus)
      ? importReturnFocus
      : $("btn-import");
  importReturnFocus = null;
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

function importFocusableElements() {
  const modal = $("import-modal");
  if (!modal) return [];
  return Array.from(
    modal.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )
  ).filter((el) => el.getClientRects().length > 0);
}

async function startImport() {
  if (importBusy) return;
  const textarea = $("import-pgn");
  const pgn = textarea ? textarea.value.trim() : "";
  showImportError("");
  if (!pgn) {
    showImportError("Вставь PGN партии или выбери файл.");
    if (textarea) textarea.focus();
    return;
  }
  const seq = importSeq;
  setImportBusy(true);
  let importedState = null;
  try {
    importedState = await api("/api/pgn", { pgn, side: importSide });
  } catch (err) {
    if (!importOpen || seq !== importSeq) return;
    setImportBusy(false);
    showImportError("Не получилось: " + err.message);
    return;
  }
  if (!importOpen || seq !== importSeq) return;
  setImportBusy(false);
  closeImport();
  if (reviewAbortController) cancelReview(true);
  state.review = null;
  reviewShown.clear();
  lastPoppedPly = -1;
  lastChartPath = "";
  prevCapturedMe = [];
  prevCapturedOpp = [];
  state.busy = false;
  applyState(importedState);
  if (importedState.game_over) $("result-layer").hidden = true;
  const plies = Array.isArray(importedState.moves) ? importedState.moves.length : 0;
  const plyWord = drillPlural(plies, "полуход", "полухода", "полуходов");
  addCoachMessage({
    text: `Загрузил партию из PGN: ${plies} ${plyWord}. Запускаю разбор — ошибки твоей стороны уйдут в тренажёр.`,
  });
  await reviewGame();
}

const importOverlayEl = $("import-overlay");
if (importOverlayEl) {
  importOverlayEl.addEventListener("keydown", (e) => {
    if (!importOpen) return;
    if (e.key === "Escape") {
      e.preventDefault();
      if (!importBusy) closeImport();
      return;
    }
    if (e.key !== "Tab") return;
    const items = importFocusableElements();
    if (!items.length) {
      e.preventDefault();
      return;
    }
    const modal = $("import-modal");
    const first = items[0];
    const last = items[items.length - 1];
    if (!modal || !modal.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  });
  importOverlayEl.addEventListener("click", (e) => {
    if (e.target === importOverlayEl && !importBusy) closeImport();
  });
}

const btnImport = $("btn-import");
if (btnImport) {
  btnImport.addEventListener("click", () => {
    openImport(btnImport);
  });
}
const importCloseBtn = $("import-close");
if (importCloseBtn) importCloseBtn.addEventListener("click", () => { if (!importBusy) closeImport(); });
const importCancelBtn = $("import-cancel");
if (importCancelBtn) importCancelBtn.addEventListener("click", () => { if (!importBusy) closeImport(); });
const importStartBtn = $("import-start");
if (importStartBtn) importStartBtn.addEventListener("click", startImport);
const importExampleBtn = $("import-example");
if (importExampleBtn) {
  importExampleBtn.addEventListener("click", () => {
    const textarea = $("import-pgn");
    if (!textarea) return;
    textarea.value = IMPORT_EXAMPLE_PGN;
    showImportError("");
    textarea.focus();
  });
}
const importSideEl = $("import-side");
if (importSideEl) {
  importSideEl.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-side]");
    if (b) setImportSide(b.dataset.side);
  });
}
const importFileEl = $("import-file");
if (importFileEl) {
  importFileEl.addEventListener("change", async () => {
    const f = importFileEl.files && importFileEl.files[0];
    if (!f) return;
    try {
      const text = await f.text();
      const textarea = $("import-pgn");
      if (textarea) {
        textarea.value = text;
        textarea.focus();
      }
      showImportError("");
    } catch (err) {
      showImportError("Не получилось прочитать файл: " + err.message);
    }
  });
}

/* ------------------------------------------------------------------ UI */
$("seg-color").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  pickColor = b.dataset.value;
  $("seg-color").querySelectorAll("button").forEach((x) => {
    x.classList.toggle("active", x === b);
    x.setAttribute("aria-pressed", String(x === b));
  });
});

let pickElo = 1400;

function setElo(elo) {
  pickElo = elo;
  document.querySelectorAll("#levels button").forEach((x) => {
    x.classList.toggle("active", Number(x.dataset.elo) === elo);
    x.setAttribute("aria-pressed", String(Number(x.dataset.elo) === elo));
  });
  document.querySelectorAll("#skill-cards button").forEach((x) => {
    x.classList.toggle("active", Number(x.dataset.elo) === elo);
    x.setAttribute("aria-pressed", String(Number(x.dataset.elo) === elo));
  });
}

$("levels").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  setElo(Number(b.dataset.elo));
});

$("skill-cards").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  setElo(Number(b.dataset.elo));
});

$("levels-toggle").onclick = () => {
  const list = $("levels");
  list.hidden = !list.hidden;
  $("levels-toggle").setAttribute("aria-expanded", String(!list.hidden));
  $("levels-toggle").querySelector("span").textContent = list.hidden ? "⌄" : "⌃";
  $("levels-toggle").firstChild.textContent = list.hidden ? "Показать все уровни " : "Скрыть уровни ";
};

$("modal-cancel").onclick = () => {
  hideOverlayAnimated();
  if (state.gameOver && lastState) showResult(lastState);
};
$("modal-start").onclick = () => {
  let color = pickColor;
  if (color === "random") color = Math.random() < 0.5 ? "white" : "black";
  startGame(color, pickElo, $("use-llm").checked);
};

$("btn-new").onclick = newGame;
$("btn-review").onclick = reviewGame;
const btnReviewCancel = $("review-cancel");
if (btnReviewCancel) btnReviewCancel.addEventListener("click", () => cancelReview());
/* закрытие страницы прерывает поток (abort долетит и без этого, но явно) */
window.addEventListener("pagehide", () => cancelReview());
const btnSound = $("btn-sound");
if (btnSound) btnSound.addEventListener("click", toggleSound);
updateSoundButton();
$("btn-flip").onclick = () => {
  cg.toggleOrientation();
  /* открытая панель превращения после переворота оказалась бы не на той вертикали */
  if (!$("promo").hidden) cancelPromotion();
  else if (lastState) renderEval(lastState);
};

$("btn-undo").onclick = async () => {
  if (state.busy) return;
  state.busy = true;
  try {
    applyState(await api("/api/undo", {}));
  } finally {
    state.busy = false;
    if (lastState) applyState(lastState);
  }
};

$("btn-hint").onclick = async () => {
  if (state.busy || state.gameOver) return;
  if (state.turn !== state.human) return;
  state.hintLevel = Math.min(3, state.hintLevel + 1);
  showThinking("Тренер смотрит позицию…");
  try {
    const r = await api(`/api/hint?level=${state.hintLevel}`, {});
    clearThinking();
    addCoachMessage({ text: r.text, source: "engine" });
    if (r.best) {
      setShapesAnimated([{ orig: r.best.slice(0, 2), dest: r.best.slice(2, 4), brush: "green" }]);
    }
  } catch (err) {
    clearThinking();
    addCoachMessage({ text: "Подсказка не вышла: " + err.message });
  }
};

/* ----------------------------------------------------- «Спроси тренера» */
function addUserMessage(text) {
  const el = document.createElement("div");
  el.className = "msg user";
  el.innerHTML = `<span class="tag ask">Ты</span>` + escapeHtml(text);
  chatEl.appendChild(el);
  chatEl.scrollTop = chatEl.scrollHeight;
}

let asking = false;

async function ask() {
  const input = $("ask-input");
  const text = input.value.trim();
  if (!text || asking) return;
  input.value = "";
  addUserMessage(text);
  asking = true;
  $("ask-send").disabled = true;
  showThinking("Тренер думает…");
  try {
    const r = await api("/api/ask", {
      text,
      ply: state.viewPly,
      use_llm: true,
    });
    clearThinking();
    addCoachMessage({ text: r.text, grade: r.grade || "", source: r.source });
    if (r.candidates?.length) addCandidateChoices(r.candidates);
    if (r.best_uci) {
      setShapesAnimated([{ orig: r.best_uci.slice(0, 2), dest: r.best_uci.slice(2, 4), brush: "green" }]);
    }
  } catch (err) {
    clearThinking();
    addCoachMessage({ text: "Тренер не ответил: " + err.message });
  } finally {
    asking = false;
    $("ask-send").disabled = false;
  }
}

$("ask-send").onclick = ask;
$("ask-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") ask();
});
$("history-back").onclick = backToGame;

/* быстрые вопросы тренеру */
document.querySelectorAll(".ask-chips button").forEach((b) => {
  b.onclick = () => {
    $("ask-input").value = b.dataset.q;
    $("ask-input").focus();
  };
});

/* навигация по истории стрелками, как на chess.com */
document.addEventListener("keydown", (e) => {
  if (drillOpen || lessonsOpen || importOpen) return; /* модалки владеют клавиатурой (Escape/Tab — их обработчики) */
  if (!lastState) return;
  /* Esc в первую очередь отменяет превращение — даже если фокус остался в поле вопроса */
  if (e.key === "Escape" && !$("promo").hidden) {
    cancelPromotion();
    e.preventDefault();
    return;
  }
  const tag = (e.target && e.target.tagName) || "";
  if (tag === "INPUT" || tag === "TEXTAREA") return;
  const total = state.timeline.length - 1;
  if (e.key === "ArrowLeft") {
    const cur = state.viewPly === null ? total : state.viewPly;
    if (cur > 0) { viewPosition(cur - 1); e.preventDefault(); }
  } else if (e.key === "ArrowRight") {
    if (state.viewPly === null) return;
    const next = state.viewPly + 1;
    if (next >= total) backToGame();
    else viewPosition(next);
    e.preventDefault();
  } else if (e.key === "Home") {
    viewPosition(0);
    e.preventDefault();
  } else if (e.key === "Escape" && state.viewPly !== null) {
    backToGame();
  }
});

/* ------------------------------------------------------- меню «Тренировка» */
const trainBtn = $("btn-train");
const trainMenu = $("train-menu");
const trainMenuItems = () =>
  trainMenu ? Array.from(trainMenu.querySelectorAll(".menu-item")) : [];
function closeTrainMenu(returnFocus) {
  if (!trainMenu || trainMenu.hidden) return;
  trainMenu.hidden = true;
  if (trainBtn) {
    trainBtn.setAttribute("aria-expanded", "false");
    if (returnFocus) trainBtn.focus({ preventScroll: true });
  }
}
function openTrainMenu() {
  if (!trainBtn || !trainMenu) return;
  trainMenu.hidden = false;
  trainBtn.setAttribute("aria-expanded", "true");
  const first = trainMenuItems()[0];
  if (first) first.focus({ preventScroll: true });
}
if (trainBtn && trainMenu) {
  trainBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (trainMenu.hidden) openTrainMenu();
    else closeTrainMenu(false);
  });
  trainBtn.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && trainMenu.hidden) {
      e.preventDefault();
      openTrainMenu();
    }
  });
  trainMenu.addEventListener("click", (e) => {
    if (e.target.closest(".menu-item")) closeTrainMenu(false);
  });
  trainMenu.addEventListener("keydown", (e) => {
    const items = trainMenuItems();
    if (!items.length) return;
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(i + 1 + items.length) % items.length].focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(i - 1 + items.length) % items.length].focus();
    } else if (e.key === "Home") {
      e.preventDefault();
      items[0].focus();
    } else if (e.key === "End") {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeTrainMenu(true);
    } else if (e.key === "Tab") {
      closeTrainMenu(false);
    }
  });
  document.addEventListener("click", (e) => {
    if (trainMenu.hidden) return;
    if (!e.target.closest || !e.target.closest(".nav-menu")) closeTrainMenu(false);
  });
}

/* ----------------------------------------------------------------- boot */
async function boot() {
  initBoard();
  try {
    const s = await api("/api/state");
    /* после перезагрузки доска сразу смотрит глазами игрока, а не белыми */
    if (s.human && cg.state.orientation !== s.human) cg.set({ orientation: s.human });
    applyState(s);
    if (!s.moves || !s.moves.length) {
      addCoachMessage({
        text: "Привет. Нажми «Новая партия», чтобы выбрать цвет и силу соперника.",
      });
    } else if (!chatEl.querySelector(".msg")) {
      /* партия восстановлена после перезагрузки — не оставляем чат пустым */
      addCoachMessage({
        text: s.game_over
          ? "Партия восстановлена. Она уже окончена: нажми «Разбор», и я разберу ошибки."
          : s.turn === s.human
            ? "Партия восстановлена. Твой ход — сделай его, и я прокомментирую."
            : "Партия восстановлена. Сейчас ход соперника.",
      });
    }
    if (s.turn !== s.human && !s.game_over) {
      showThinking();
      const s2 = await api("/api/opponent", {});
      clearThinking();
      applyState(s2);
    }
  } catch (e) {
    addCoachMessage({ text: "Сервер не отвечает: " + e.message });
  }
}

boot();

/* ------------------------------------------------------------- тактические задачи Lichess */
let puzzleCg = null;
let puzzleToken = null;
let puzzleFen = null;
let puzzleLegal = [];
let puzzleReturnFocus = null;
let puzzleSolved = 0;
try {
  puzzleSolved = Math.max(0, Number(sessionStorage.getItem("coach-puzzles-solved") || 0) || 0);
} catch (e) {}
let puzzleBusy = false;
let puzzleSeq = 0;
let puzzleInertElements = [];
const puzzleOverlay = $("puzzles-overlay");
const puzzleStatus = $("puzzles-status");
const puzzleEmpty = $("puzzles-empty");
const puzzleEmptyText = $("puzzles-empty-text");
const puzzleBoardWrap = $("puzzles-board-wrap");
const puzzleProgress = $("puzzles-progress");

function setPuzzleStatus(text, kind) {
  if (!puzzleStatus) return;
  puzzleStatus.textContent = text || "";
  puzzleStatus.className = "puzzles-status" + (kind ? " " + kind : "");
}

function setPuzzleProgress() {
  if (puzzleProgress) puzzleProgress.textContent = `Решено: ${puzzleSolved}`;
}

function hidePuzzlePromo() {
  const promo = $("puzzles-promo");
  if (!promo) return;
  promo.hidden = true;
  promo.innerHTML = "";
}

function showPuzzleEmpty(message) {
  hidePuzzlePromo();
  if (puzzleBoardWrap) puzzleBoardWrap.hidden = true;
  if (puzzleEmpty) puzzleEmpty.hidden = !message;
  if (puzzleEmptyText) puzzleEmptyText.textContent = message || "";
}

function hidePuzzleEmpty() {
  if (puzzleEmpty) puzzleEmpty.hidden = true;
  if (puzzleBoardWrap) puzzleBoardWrap.hidden = false;
}

function puzzleBoard(fen) {
  puzzleFen = fen;
  const info = drillLegalPosition(fen);
  puzzleLegal = info.legal;
  const turn = info.turn;
  hidePuzzleEmpty();
  const opts = {
    fen, orientation: turn, turnColor: turn, check: info.inCheck ? turn : false,
    lastMove: [],
    coordinates: true,
    animation: { enabled: !matchMedia("(prefers-reduced-motion: reduce)").matches, duration: 180 },
    movable: {
      free: false, color: turn, dests: destsMap(puzzleLegal), showDests: true,
      events: {
        after: (orig, dest) => {
          if (!puzzleToken || puzzleBusy) return;
          const candidates = puzzleLegal.filter((u) => u.startsWith(orig + dest) && u.length === 5);
          if (candidates.length) {
            puzzleBoard(puzzleFen);
            puzzlePromotion(orig, candidates);
          } else {
            puzzleSubmit(orig + dest);
          }
        },
      },
    },
    premovable: { enabled: false },
    draggable: { enabled: true },
    drawable: { enabled: false },
  };
  if (puzzleCg) puzzleCg.set(opts);
  else puzzleCg = Chessground($("puzzles-board"), opts);
}

function puzzlePromotion(from, moves) {
  const promo = $("puzzles-promo");
  if (!promo) return;
  const color = String(puzzleFen || "").split(/\s+/)[1] === "b" ? "b" : "w";
  const buttons = ["q", "r", "b", "n"]
    .map((code) => ({ code, move: moves.find((u) => u.endsWith(code)) }))
    .filter((item) => item.move)
    .map(
      ({ code, move }) =>
        `<button type="button" data-m="${move}" aria-label="Превратить в ${PROMO_NAME[code]}" title="Превратить в ${PROMO_NAME[code]}" style="background-image:url('${pieceUrl(`${color}${code.toUpperCase()}`)}')"></button>`
    )
    .join("");
  promo.innerHTML =
    '<div class="drill-promo-panel"><div class="drill-promo-choices">' +
    buttons +
    '</div><button type="button" class="cancel" aria-label="Отменить превращение">Отмена</button></div>';
  promo.hidden = false;
  promo.querySelectorAll("button[data-m]").forEach((button) => {
    button.onclick = () => {
      hidePuzzlePromo();
      puzzleSubmit(button.dataset.m);
    };
  });
  const cancel = promo.querySelector(".cancel");
  if (cancel) cancel.onclick = () => {
    hidePuzzlePromo();
    puzzleBoard(puzzleFen);
  };
  const first = promo.querySelector("button[data-m]");
  if (first) first.focus();
}

async function puzzleSubmit(uci) {
  if (!puzzleToken || puzzleBusy || !puzzleLegal.includes(uci)) return;
  const token = puzzleToken;
  const seq = puzzleSeq;
  puzzleBusy = true;
  puzzleLegal = [];
  if (puzzleCg) {
    puzzleCg.set({
      lastMove: [uci.slice(0, 2), uci.slice(2, 4)],
      movable: { free: false, color: undefined, dests: new Map() },
    });
  }
  try {
    const result = await api("/api/puzzles/answer", { token, uci });
    if (seq !== puzzleSeq || !puzzleOverlay || puzzleOverlay.hidden) return;
    if (!result.correct) {
      setPuzzleStatus("Неверно. Попробуй другой ход.", "err");
      puzzleBoard(puzzleFen);
      return;
    }
    if (result.complete) {
      puzzleToken = null;
      puzzleLegal = [];
      puzzleSolved += 1;
      try { sessionStorage.setItem("coach-puzzles-solved", String(puzzleSolved)); } catch (e) {}
      setPuzzleProgress();
      setPuzzleStatus("Верно. Задача решена! Нажми «Следующая».", "ok");
      if (puzzleCg) puzzleCg.set({ movable: { free: false, color: undefined, dests: new Map() } });
      return;
    }
    setPuzzleStatus(result.reply ? `Верно. Ответ соперника: ${result.reply}. Продолжай.` : "Верно. Продолжай решение.", "ok");
    puzzleBoard(result.fen);
  } catch (error) {
    if (seq === puzzleSeq && puzzleOverlay && !puzzleOverlay.hidden) {
      setPuzzleStatus(error.message, "err");
      puzzleBoard(puzzleFen);
    }
  } finally {
    if (seq === puzzleSeq) puzzleBusy = false;
  }
}

async function puzzleNext() {
  const seq = ++puzzleSeq;
  puzzleToken = null;
  puzzleBusy = false;
  puzzleLegal = [];
  showPuzzleEmpty("");
  setPuzzleStatus("Подбираю задачу…");
  const min = Number(String($("puzzles-rating-min")?.value || "").trim());
  const max = Number(String($("puzzles-rating-max")?.value || "").trim());
  const theme = String($("puzzles-theme")?.value || "").trim();
  if (!Number.isInteger(min) || !Number.isInteger(max) || min < 0 || max > 4000 || min > max) {
    setPuzzleStatus("Проверь диапазон: целые числа от 0 до 4000, «от» не больше «до».", "err");
    return;
  }
  try {
    const params = new URLSearchParams({ rating_min: String(min), rating_max: String(max) });
    if (theme) params.set("theme", theme);
    const item = await api(`/api/puzzles/next?${params.toString()}`);
    if (seq !== puzzleSeq || !puzzleOverlay || puzzleOverlay.hidden) return;
    if (item.empty) {
      setPuzzleStatus("Задач не нашлось");
      showPuzzleEmpty(item.message || "База задач пуста. Запусти python scripts/fetch_puzzles.py.");
      return;
    }
    puzzleToken = item.token;
    const themes = String(item.themes || "").trim();
    setPuzzleStatus(`Рейтинг ${item.rating}${themes ? " · " + themes : ""}`);
    puzzleBoard(item.fen);
  } catch (error) {
    if (seq !== puzzleSeq) return;
    showPuzzleEmpty(error.message);
    setPuzzleStatus("Не получилось загрузить задачу", "err");
  }
}

function openPuzzles() {
  if (!puzzleOverlay || !puzzleOverlay.hidden) return;
  puzzleReturnFocus = document.activeElement;
  puzzleSeq++;
  puzzleToken = null;
  puzzleBusy = false;
  puzzleLegal = [];
  puzzleOverlay.hidden = false;
  puzzleInertElements = [...document.body.children].filter(
    (el) => el !== puzzleOverlay && el instanceof HTMLElement && !el.hasAttribute("inert")
  );
  for (const el of puzzleInertElements) el.setAttribute("inert", "");
  setPuzzleProgress();
  hidePuzzlePromo();
  showPuzzleEmpty("");
  $("puzzles-close").focus();
  puzzleNext();
}

function closePuzzles() {
  if (!puzzleOverlay || puzzleOverlay.hidden) return;
  puzzleOverlay.hidden = true;
  puzzleSeq++;
  puzzleToken = null;
  puzzleBusy = false;
  puzzleLegal = [];
  hidePuzzlePromo();
  for (const el of puzzleInertElements) el.removeAttribute("inert");
  puzzleInertElements = [];
  puzzleReturnFocus?.focus?.();
}

$("btn-puzzles")?.addEventListener("click", openPuzzles);
$("puzzles-close")?.addEventListener("click", closePuzzles);
$("puzzles-close-btn")?.addEventListener("click", closePuzzles);
$("puzzles-next")?.addEventListener("click", puzzleNext);
puzzleOverlay?.addEventListener("click", (event) => {
  if (event.target === puzzleOverlay) closePuzzles();
});
["puzzles-rating-min", "puzzles-rating-max", "puzzles-theme"].forEach((id) => {
  $(id)?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      puzzleNext();
    }
  });
});
document.addEventListener("keydown", (event) => {
  if (!puzzleOverlay || puzzleOverlay.hidden) return;
  if (event.key === "Escape") {
    event.preventDefault();
    const promo = $("puzzles-promo");
    if (promo && !promo.hidden) {
      hidePuzzlePromo();
      puzzleBoard(puzzleFen);
    } else {
      closePuzzles();
    }
    return;
  }
  if (event.key === "Tab") {
    const modal = $("puzzles-modal");
    if (!modal) return;
    const focusable = [...modal.querySelectorAll("button:not([disabled]), [href], input, textarea, select")];
    if (!focusable.length) return;
    const first = focusable[0], last = focusable.at(-1);
    if (!modal.contains(document.activeElement)) { event.preventDefault(); first.focus(); }
    else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  }
});
