import {
  $,
  $$,
  api,
  toast,
  state,
  escapeHtml,
  normalizeNFC,
  setRecordState,
  cleanupAudio,
  navigate,
} from "./utils.js";
import { FLASH_MESSAGE_KEY, EVALUATION_TIMEOUT_MS } from "./config.js";

/* ============================================================
   STATE MODUL LATIHAN
   - mode "exam": ujian resmi (soal, nilai, bonus, kelulusan dihitung BACKEND)
   - mode "free": latihan bebas (tidak ada passing grade, tidak disimpan)
============================================================ */
const PASSING_PERCENT = 60;
const TRANSLATE_TIMEOUT_MS = 90000;

let mode = "exam";
let levelRows = [];
let freeUnlocked = false;
let session = null;
let progress = null;
let phase = "idle";
let phaseTotal = 0;
let phaseDone = 0;
let answeredIds = new Set();
let offerPending = false;
let finalized = false;

// Cache hanya berlaku selama halaman latihan terbuka.
const meaningCache = new Map();
let meaningRequestId = 0;

const userId = () => Number(state.user?.id_pengguna);
const currentWord = () => state.words[state.wordIndex] || null;

/* ============================================================
   TAMPILAN UMUM
============================================================ */
function phaseLabel() {
  if (phase === "bonus") return "Bonus";
  if (phase === "free") return "Latihan";
  return "Soal";
}

function updateTestProgress() {
  const total = phaseTotal;
  const node = $("#testProgress");

  if (node) {
    node.textContent = total
      ? `${phaseLabel()} ${phaseDone} dari ${total}`
      : "Belum dimulai";
  }

  const progressBar = $("#testProgressBar");
  if (progressBar) {
    progressBar.style.width = `${total ? Math.min(100, (phaseDone / total) * 100) : 0}%`;
  }

  const track = $(".test-progress-track");
  if (track) {
    track.setAttribute("aria-valuemax", String(total || 1));
    track.setAttribute("aria-valuenow", String(phaseDone));
  }

  const button = $("#finishPracticeBtn");
  if (button) {
    button.disabled = !finalized;
    button.textContent = finalized
      ? mode === "free"
        ? "Selesai · Ke Beranda →"
        : "Selesai · Buka Riwayat →"
      : total
        ? `Selesaikan ${phaseLabel().toLowerCase()} (${phaseDone}/${total})`
        : "Selesaikan Tes";
    button.title = finalized
      ? "Lanjutkan"
      : "Aktif setelah seluruh soal pada sesi ini selesai";
    button.classList.toggle("is-ready", finalized);
  }
}

function updateExamStatus() {
  const box = $("#examStatus");
  if (!box) return;

  if (mode !== "exam" || !progress) {
    box.classList.add("hidden");
    return;
  }

  box.classList.remove("hidden");
  const bonusText = progress.benar_bonus ? ` + bonus ${progress.benar_bonus}` : "";
  $("#examStatusText").textContent =
    `Jawaban benar: ${progress.benar_utama}${bonusText} · Minimal ${progress.minimal_benar} dari ${progress.total_soal} (${PASSING_PERCENT}%)`;

  const badge = $("#examStatusBadge");
  const reached = Boolean(progress.mencapai_minimum);
  badge.textContent = reached
    ? "Target 60% tercapai ✓"
    : `Kurang ${progress.kekurangan} jawaban benar`;
  badge.classList.toggle("reached", reached);

  $("#examMeterFill").style.width =
    `${Math.min(100, (progress.kredit / progress.total_soal) * 100)}%`;
  $(".exam-meter")?.classList.toggle("reached", reached);
}

function resetResultView(showResult = false) {
  $("#levelPicker").classList.toggle("hidden", showResult);
  $(".practice-layout").classList.toggle("hidden", showResult);
  $("#evalUnavailablePanel").classList.toggle("hidden", !showResult);
  $("#bonusHost").classList.add("hidden");
  $("#bonusHost").innerHTML = "";
  $(".mode-switch")?.classList.toggle("hidden", showResult);
  $("#freeControls").classList.toggle("hidden", showResult || mode !== "free");
}

function updateModeUi() {
  $("#modeExamBtn").classList.toggle("active", mode === "exam");
  $("#modeFreeBtn").classList.toggle("active", mode === "free");
  $("#modeExamBtn").setAttribute("aria-selected", String(mode === "exam"));
  $("#modeFreeBtn").setAttribute("aria-selected", String(mode === "free"));
  $("#modeFreeBtn").classList.toggle("is-locked", !freeUnlocked);

  const lock = $("#modeFreeLock");
  if (lock) lock.classList.toggle("hidden", freeUnlocked);

  $("#freeControls").classList.toggle("hidden", mode !== "free");
  $("#levelHint").textContent =
    mode === "exam"
      ? "Nilai minimal untuk lulus: 60%."
      : "Pilih level HSK, tentukan jumlah kata, lalu tekan Mulai Latihan.";
}

/* ============================================================
   PROGRES LEVEL (dibaca dari backend)
============================================================ */
async function loadLevelProgress() {
  if (!state.user?.id_pengguna) {
    levelRows = [];
    freeUnlocked = false;
    return;
  }

  const rows = await api(
    `/api/progres-level/pengguna/${encodeURIComponent(userId())}`,
  );
  levelRows = Array.isArray(rows) ? rows : [];
  freeUnlocked = levelRows.length > 0 && levelRows.every((row) => row.status_selesai);
  state.levels = levelRows;
}

function renderLevels() {
  const picker = $("#levelPicker");

  if (!levelRows.length) {
    picker.innerHTML =
      '<p class="muted">API belum mengembalikan daftar level latihan.</p>';
    return;
  }

  picker.innerHTML = levelRows
    .map((row, index) => {
      const id = Number(row.id_level);
      const selected = id === Number(state.levelId) ? " selected" : "";
      const locked = mode === "exam" ? row.terkunci : !freeUnlocked;
      const number = String(index + 1).padStart(2, "0");
      const name = escapeHtml(row.nama_level || `Level ${index + 1}`);

      let status;
      if (mode === "free") {
        status = freeUnlocked
          ? `HSK ${id} · ${row.jumlah_kata_tersedia} kata`
          : "Lulus semua level dulu";
      } else if (row.terkunci) {
        status = `Capai ${PASSING_PERCENT}% di Level ${id - 1}`;
      } else if (row.status_selesai) {
        status = `HSK ${id} · Lulus · Bisa diulang`;
      } else {
        status = `HSK ${id} · ${row.jumlah_soal} soal · Terbuka`;
      }

      return `
        <button
          class="level-option${selected}${locked ? " locked" : ""}${row.status_selesai ? " completed" : ""}"
          data-level="${id}"
          type="button"
          ${locked ? 'disabled aria-disabled="true"' : ""}
        >
          <span>${number}</span>
          <strong>${name}</strong>
          <small>${escapeHtml(status)}</small>
        </button>`;
    })
    .join("");

  $$('[data-level]').forEach((button) => {
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      const id = Number(button.dataset.level);

      if (mode === "exam") {
        await startExam(id);
      } else {
        state.levelId = id;
        renderLevels();
        updateFreeHint();
      }
    });
  });
}

function updateFreeHint() {
  const row = levelRows.find((r) => Number(r.id_level) === Number(state.levelId));
  const hint = $("#freeHint");
  if (!hint) return;

  hint.textContent = row
    ? `Level ${row.id_level} (HSK ${row.id_level}) memiliki ${row.jumlah_kata_tersedia} kata. Hasil latihan bebas tidak memengaruhi nilai ujian maupun level.`
    : "Pilih level terlebih dahulu.";
}

/* ============================================================
   ARTI OTOMATIS (ARGOS TRANSLATE OFFLINE)
============================================================ */
function hideMeaning() {
  // Naikkan ID agar respons terjemahan sebelumnya tidak dapat mengubah tampilan.
  meaningRequestId += 1;

  const box = $("#meaningBox");
  if (box) {
    box.classList.add("hidden");
    box.classList.remove("is-error");
    box.innerHTML = "";
  }
}

function renderMeaning(data) {
  const box = $("#meaningBox");
  if (!box) return;

  box.classList.remove("hidden", "is-error");
  box.innerHTML = `
    <span class="meaning-label">ARTI BAHASA INDONESIA</span>
    <strong>${escapeHtml(data.arti)}</strong>
  `;
}

async function loadMeaning(word) {
  if (!word || !word.hanzi) return;

  const box = $("#meaningBox");
  if (!box) return;

  const key = String(word.hanzi).trim();
  const requestId = ++meaningRequestId;

  const isCurrentWord = () => {
    const current = currentWord();
    return (
      requestId === meaningRequestId &&
      current?.hanzi === key &&
      String(current?.id_kata) === String(word.id_kata)
    );
  };

  // Jika kata yang sama pernah diterjemahkan, gunakan cache halaman.
  if (meaningCache.has(key)) {
    renderMeaning(meaningCache.get(key));
    return;
  }

  box.classList.remove("hidden", "is-error");
  box.innerHTML = '<span class="meaning-loading">Menerjemahkan arti...</span>';

  try {
    const res = await api("/api/terjemah", {
      method: "POST",
      body: JSON.stringify({ hanzi: key }),
      timeoutMs: TRANSLATE_TIMEOUT_MS,
    });

    if (!isCurrentWord()) return;

    const arti = String(res?.arti || "").trim();
    if (!arti) {
      throw new Error("Terjemahan tidak tersedia.");
    }

    const data = {
      arti,
      inggris: res.arti_inggris || "",
    };

    meaningCache.set(key, data);
    renderMeaning(data);
  } catch (error) {
    if (!isCurrentWord()) return;

    box.classList.remove("hidden");
    box.classList.add("is-error");
    box.innerHTML = `
      <strong>Arti belum tersedia</strong>
      <span class="meaning-loading">${escapeHtml(error.message || "Terjadi masalah saat menerjemahkan.")}</span>
      <button id="retryMeaning" class="text-button" type="button">Coba terjemahkan lagi</button>
    `;
    $("#retryMeaning")?.addEventListener("click", () => loadMeaning(word), { once: true });

    console.warn("Terjemahan gagal:", error.message);
  }
}

/* ============================================================
   KATA TARGET
============================================================ */
function renderWord() {
  const word = currentWord();

  if (!word) {
    hideMeaning();

    const message =
      phase === "idle" && mode === "free"
        ? "Pilih level, atur jumlah kata, lalu tekan Mulai Latihan."
        : "Tidak ada kata acuan yang dapat ditampilkan.";

    $("#wordDisplay").innerHTML = `<span class="meaning">${escapeHtml(message)}</span>`;
    $("#wordCounter").textContent = "0 kata";
    $("#prevWord").disabled = true;
    $("#nextWord").disabled = true;
    updateTestProgress();
    return;
  }

  const done = answeredIds.has(word.id_kata);

  $("#wordDisplay").innerHTML = `
    <span class="hanzi">${escapeHtml(word.hanzi)}</span>
    <span class="pinyin">${escapeHtml(normalizeNFC(word.pinyin))}</span>
    <span class="meaning">${done ? "Kata ini sudah dijawab. Lanjut ke kata berikutnya." : "Ucapkan kata di atas"}</span>
  `;

  // Arti diminta otomatis setiap kali target kata berubah.
  loadMeaning(word);

  $("#wordCounter").textContent =
    `Kata ${state.wordIndex + 1} dari ${state.words.length}`;

  $("#prevWord").disabled = state.wordIndex === 0;
  $("#nextWord").disabled = state.wordIndex >= state.words.length - 1;

  updateTestProgress();
  setRecordingControls("ready");
}

function goToNextUnanswered() {
  const n = state.words.length;
  for (let step = 1; step <= n; step++) {
    const i = (state.wordIndex + step) % n;
    if (!answeredIds.has(state.words[i].id_kata)) {
      state.wordIndex = i;
      return true;
    }
  }
  return false;
}

/* ============================================================
   PERSIAPAN SESI
============================================================ */
function removeBonusOffer() {
  const host = $("#bonusHost");
  if (host) {
    host.innerHTML = "";
    host.classList.add("hidden");
  }
}

async function prepareSessionUi() {
  const sessionId = (state.sessionId || 0) + 1;
  state.sessionId = sessionId;

  state.recording = false;
  state.busy = false;
  state.requestingRecording = false;
  state.samples = [];

  await cleanupAudio();

  const sampleAudio = $("#sampleAudio");
  if (sampleAudio) {
    sampleAudio.pause();
    sampleAudio.removeAttribute("src");
    sampleAudio.load();
    sampleAudio.classList.add("hidden");
  }

  if (state.recordingUrl) {
    URL.revokeObjectURL(state.recordingUrl);
    state.recordingUrl = null;
  }

  state.testCount = 0;
  state.testResults = [];
  state.words = [];
  state.wordIndex = 0;
  session = null;
  progress = null;
  phase = "idle";
  phaseTotal = 0;
  phaseDone = 0;
  answeredIds = new Set();
  offerPending = false;
  finalized = false;

  removeBonusOffer();
  hideMeaning();
  updateExamStatus();
  updateTestProgress();
  resetResultView(false);
  setRecordState("Siap merekam");
  return sessionId;
}

/* ============================================================
   UJIAN RESMI
============================================================ */
async function startExam(levelId) {
  const sid = await prepareSessionUi();
  state.levelId = levelId;
  $("#wordCounter").textContent = "Menyiapkan soal…";

  try {
    await loadLevelProgress();
    if (sid !== state.sessionId) return;

    const data = await api("/api/ujian/mulai", {
      method: "POST",
      body: JSON.stringify({ id_pengguna: userId(), id_level: levelId }),
    });
    if (sid !== state.sessionId) return;

    session = data;
    progress = data.progres;
    phase = "utama";
    phaseTotal = data.soal.length;
    phaseDone = 0;
    state.words = data.soal;
    state.wordIndex = 0;
  } catch (error) {
    if (sid !== state.sessionId) return;
    state.words = [];
    phase = "idle";
    toast(error.message, true);
  }

  renderLevels();
  updateExamStatus();
  renderWord();
  setRecordingControls("ready");
}

function showBonusOffer() {
  offerPending = true;
  setRecordingControls("ready");

  const host = $("#bonusHost");
  const p = progress;
  host.innerHTML = `
    <section class="bonus-offer">
      <div class="bonus-offer__content">
        <span class="bonus-offer__eyebrow">Kesempatan perbaikan</span>
        <h3>Ambil Soal Bonus?</h3>
        <p class="bonus-offer__facts">
          Nilai saat ini: ${p.nilai_utama}% (${p.benar_utama}/${p.total_soal} benar).<br />
          Kredit kelulusan: ${p.kredit} · Minimal: ${p.minimal_benar}.<br />
          Kekurangan: <strong>${p.kekurangan}</strong> jawaban benar.
        </p>
        <p>Kamu akan mendapat ${p.kekurangan} soal bonus. Setiap jawaban bonus yang benar menambah kredit kelulusan.</p>
        <div class="bonus-offer__actions">
          <button type="button" id="takeBonusBtn" class="btn-primary">Ambil ${p.kekurangan} Soal Bonus</button>
          <button type="button" id="skipBonusBtn" class="btn-secondary">Selesai Tanpa Bonus</button>
        </div>
      </div>
    </section>`;
  host.classList.remove("hidden");
  $(".practice-layout").classList.add("hidden");
  $("#levelPicker").classList.add("hidden");

  $("#takeBonusBtn").addEventListener("click", startBonus, { once: true });
  $("#skipBonusBtn").addEventListener("click", () => finalizeExam(state.sessionId), { once: true });
  host.scrollIntoView({ behavior: "smooth", block: "center" });
}

function showSaveRetry(message) {
  const host = $("#bonusHost");
  host.innerHTML = `
    <section class="bonus-offer">
      <div class="bonus-offer__content">
        <h3>Hasil belum tersimpan</h3>
        <p>${escapeHtml(message)}</p>
        <div class="bonus-offer__actions">
          <button type="button" id="retrySaveBtn" class="btn-primary">Coba Simpan Lagi</button>
        </div>
      </div>
    </section>`;
  host.classList.remove("hidden");
  $(".practice-layout").classList.add("hidden");
  $("#retrySaveBtn").addEventListener("click", () => finalizeExam(state.sessionId), { once: true });
}

async function startBonus() {
  const sid = state.sessionId;
  try {
    const data = await api(`/api/ujian/${encodeURIComponent(session.session_id)}/bonus`, {
      method: "POST",
      body: JSON.stringify({ id_pengguna: userId() }),
    });
    if (sid !== state.sessionId) return;

    progress = data.progres;
    phase = "bonus";
    phaseTotal = data.soal.length;
    phaseDone = 0;
    answeredIds = new Set();
    state.words = data.soal;
    state.wordIndex = 0;
    offerPending = false;

    removeBonusOffer();
    $(".practice-layout").classList.remove("hidden");
    $("#levelPicker").classList.add("hidden");
    updateExamStatus();
    renderWord();
    setRecordState("Siap merekam · Soal Bonus");
    toast(`Soal bonus dimulai: ${data.jumlah} soal. Jawaban benar menambah kredit kelulusan.`);
  } catch (error) {
    toast(error.message || "Gagal memuat soal bonus.", true);
    showBonusOffer();
  }
}

async function finalizeExam(sid = state.sessionId) {
  if (sid !== state.sessionId || finalized) return;

  try {
    const result = await api(`/api/ujian/${encodeURIComponent(session.session_id)}/selesai`, {
      method: "POST",
      body: JSON.stringify({ id_pengguna: userId() }),
    });
    if (sid !== state.sessionId) return;

    finalized = true;
    offerPending = false;
    removeBonusOffer();
    renderExamResult(result);

    try {
      await loadLevelProgress();
      renderLevels();
    } catch (progressError) {
      console.warn("Gagal memperbarui status level:", progressError.message);
    }
  } catch (error) {
    if (sid !== state.sessionId) return;
    toast(error.message, true);
    showSaveRetry(error.message);
  }
}

/* ============================================================
   HASIL (ujian resmi dan latihan bebas)
============================================================ */
function fillDetailList() {
  const results = state.testResults;
  $("#detailsList").innerHTML = results
    .map((result, index) => {
      const rowClass =
        result.status === "correct" ? "correct" : result.status === "incorrect" ? "incorrect" : "pending";
      const label =
        result.status === "correct" ? "✓ Tepat" : result.status === "incorrect" ? "✕ Tidak Tepat" : "Belum Dinilai";
      const bonusLabel = result.phase === "bonus" ? '<small class="bonus-result-label">Bonus</small>' : "";

      return `
      <div class="detail-row ${rowClass}">
        <span class="result-number">${String(index + 1).padStart(2, "0")}</span>
        <div class="result-word">
          <strong class="detail-hanzi">${escapeHtml(result.hanzi)}</strong>
          <span class="detail-pinyin">${escapeHtml(result.pinyin)}</span>
          ${bonusLabel}
          <small class="recognition-text">${escapeHtml(result.scoreText || "Belum ada rincian kesalahan.")}</small>
        </div>
        <span class="status-tag">${label}</span>
      </div>`;
    })
    .join("");

  const correct = results.filter((r) => r.status === "correct").length;
  const incorrect = results.filter((r) => r.status === "incorrect").length;
  const pending = results.filter((r) => r.status === "pending").length;
  $("#resultCorrect").textContent = String(correct);
  $("#resultIncorrect").textContent = String(incorrect);
  $("#resultPending").textContent = String(pending);
}

function showResultPanel() {
  $("#levelPicker").classList.add("hidden");
  $(".practice-layout").classList.add("hidden");
  $("#freeControls").classList.add("hidden");
  $(".mode-switch")?.classList.add("hidden");
  $("#evalUnavailablePanel").classList.remove("hidden");
  setRecordingControls("ready");
  updateTestProgress();
  $("#evalUnavailablePanel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderExamResult(r) {
  $("#resultEyebrow").textContent = "UJIAN SELESAI";
  $("#resultTitle").textContent = `Hasil Ujian Level ${r.id_level} (HSK ${r.id_level})`;
  $("#resultSubtitle").textContent = `Passing grade ${PASSING_PERCENT}% · minimal ${r.minimal_benar} dari ${r.total_soal} jawaban benar.`;
  $("#resultScore").textContent = String(Math.round(r.nilai_kelulusan));

  const rows = [
    ["Nilai ujian utama", `${r.nilai_utama}%`],
    ["Jawaban benar ujian utama", `${r.benar_utama}/${r.total_soal}`],
    ["Soal bonus", String(r.total_bonus)],
    ["Kredit jawaban benar bonus", String(r.kredit_bonus)],
    ["Nilai kelulusan setelah bonus", `${r.nilai_kelulusan}%`],
  ];
  const list = $("#examBreakdown");
  list.innerHTML =
    rows.map(([k, v]) => `<li><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></li>`).join("") +
    `<li class="${r.lulus ? "status-pass" : "status-fail"}"><span>Status</span><strong>${r.lulus ? "LULUS" : "BELUM LULUS"}</strong></li>`;
  list.classList.remove("hidden");

  $("#resultNotice").textContent =
    `${r.pesan}${r.tersimpan ? " Hasil tersimpan di riwayat." : ""}` +
    (r.lulus ? "" : ` Kekurangan: ${r.kekurangan} jawaban benar.`);

  $("#repeatBtn").textContent = "Ulangi Ujian";
  $("#finishBtn").textContent = "Selesai · Buka Riwayat →";
  fillDetailList();
  showResultPanel();
  toast(r.lulus ? "Ujian selesai. Status: LULUS." : "Ujian selesai. Status: BELUM LULUS.", !r.lulus);
}

function finishFree() {
  finalized = true;
  const results = state.testResults;
  const correct = results.filter((r) => r.status === "correct").length;
  const incorrect = results.filter((r) => r.status === "incorrect").length;
  const assessed = correct + incorrect;
  const score = assessed ? Math.round((correct / assessed) * 100) : null;

  $("#resultEyebrow").textContent = "LATIHAN BEBAS SELESAI";
  $("#resultTitle").textContent = `Ringkasan latihan bebas · HSK ${state.levelId}`;
  $("#resultSubtitle").textContent = "Latihan bebas tidak memiliki passing grade.";
  $("#resultScore").textContent = score == null ? "-" : String(score);

  const list = $("#examBreakdown");
  list.innerHTML = `
    <li><span>Jumlah kata dilatih</span><strong>${results.length}</strong></li>
    <li><span>Pelafalan tepat</span><strong>${correct}</strong></li>
    <li><span>Pelafalan tidak tepat</span><strong>${incorrect}</strong></li>`;
  list.classList.remove("hidden");

  $("#resultNotice").textContent =
    "Latihan bebas tidak mengubah status level, tidak dihitung sebagai nilai ujian resmi, dan tidak disimpan ke riwayat resmi.";
  $("#repeatBtn").textContent = "Latihan Lagi";
  $("#finishBtn").textContent = "Selesai · Ke Beranda →";
  fillDetailList();
  showResultPanel();
  toast(`Latihan selesai: ${correct} dari ${results.length} kata tepat.`);
}

/* ============================================================
   LATIHAN BEBAS
============================================================ */
async function startFree() {
  if (!freeUnlocked) {
    return toast("Latihan Bebas terbuka setelah Level 1, 2, dan 3 berhasil dibuka.", true);
  }
  if (!state.levelId) return toast("Pilih level terlebih dahulu.", true);

  const select = $("#freeCountSelect").value;
  const count = select === "custom" ? Number($("#freeCountCustom").value) : Number(select);
  if (!Number.isInteger(count) || count < 1) {
    return toast("Masukkan jumlah kata berupa bilangan bulat minimal 1.", true);
  }

  const sid = await prepareSessionUi();
  try {
    const data = await api(
      `/api/latihan-bebas/kata?id_pengguna=${encodeURIComponent(userId())}&id_level=${encodeURIComponent(state.levelId)}&jumlah=${encodeURIComponent(count)}`,
    );
    if (sid !== state.sessionId) return;

    state.words = data.soal;
    state.wordIndex = 0;
    phase = "free";
    phaseTotal = data.soal.length;
    phaseDone = 0;
    renderWord();
    setRecordState("Siap merekam");
  } catch (error) {
    if (sid !== state.sessionId) return;
    renderWord();
    toast(error.message, true);
  }
}

async function switchMode(next) {
  if (next === mode) return;
  if (next === "free" && !freeUnlocked) {
    return toast("Latihan Bebas terbuka setelah Level 1, 2, dan 3 berhasil dibuka dengan nilai minimal 60%.", true);
  }

  mode = next;
  await prepareSessionUi();
  updateModeUi();
  renderLevels();

  if (mode === "exam") {
    await startExam(state.levelId || Number(levelRows[0]?.id_level) || 1);
  } else {
    if (!state.levelId) state.levelId = Number(levelRows[0]?.id_level) || 1;
    renderLevels();
    updateFreeHint();
    renderWord();
  }
}

/* ============================================================
   PEREKAMAN AUDIO
============================================================ */
function setRecordingControls(ctl = "ready") {
  const button = $("#recordBtn");
  if (!button) return;

  const title = button.querySelector("strong");
  const hint = button.querySelector("small");
  const icon = button.querySelector(".round-icon");
  const word = currentWord();
  const done = finalized || offerPending || phase === "idle" || phaseDone >= phaseTotal || !word;
  const alreadyAnswered = Boolean(word) && answeredIds.has(word.id_kata);

  button.classList.remove("hidden");
  button.style.removeProperty("display");
  button.classList.toggle("is-recording", ctl === "recording");

  if (ctl === "requesting") {
    button.disabled = true;
    if (icon) icon.textContent = "🎙";
    if (title) title.textContent = "Menyiapkan Mikrofon…";
    if (hint) hint.textContent = "Izinkan akses mikrofon untuk melanjutkan";
    return;
  }

  if (ctl === "recording") {
    button.disabled = false;
    if (icon) icon.textContent = "■";
    if (title) title.textContent = "Berhenti & Nilai";
    if (hint) hint.textContent = "Tekan tombol ini setelah selesai mengucapkan kata";
    button.setAttribute("aria-label", "Berhenti merekam dan nilai pelafalan");
    return;
  }

  if (ctl === "processing") {
    button.disabled = true;
    if (icon) icon.textContent = "…";
    if (title) title.textContent = "Menilai Rekaman…";
    if (hint) hint.textContent = "Tunggu hasil sebelum tes berikutnya";
    button.setAttribute("aria-label", "Rekaman sedang dinilai");
    return;
  }

  button.classList.remove("is-recording");
  button.classList.toggle("hidden", done);
  button.disabled = done || alreadyAnswered;
  if (icon) icon.textContent = "🎙";
  if (title) title.textContent = "Mulai Merekam";
  if (hint) hint.textContent = alreadyAnswered ? "Kata ini sudah dijawab" : "Ucapkan kata di layar";
  button.setAttribute("aria-label", "Mulai merekam pelafalan");
}

function downsample(input, fromRate, toRate) {
  if (fromRate === toRate) return input;

  const ratio = fromRate / toRate;
  const out = new Float32Array(Math.floor(input.length / ratio));

  for (let i = 0; i < out.length; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(Math.floor((i + 1) * ratio), input.length);
    let sum = 0;

    for (let j = start; j < end; j++) {
      sum += input[j];
    }

    out[i] = end > start ? sum / (end - start) : 0;
  }

  return out;
}

function encodeWav(samples, sampleRate = 16000) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);

  const write = (offset, string) => {
    for (let i = 0; i < string.length; i++) {
      view.setUint8(offset + i, string.charCodeAt(i));
    }
  };

  write(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, samples.length * 2, true);

  let offset = 44;
  for (const value of samples) {
    const sample = Math.max(-1, Math.min(1, value));
    view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
    offset += 2;
  }

  return new Blob([buffer], { type: "audio/wav" });
}

function setAudioPreview(audioFile) {
  if (state.recordingUrl) {
    URL.revokeObjectURL(state.recordingUrl);
  }

  state.recordingUrl = URL.createObjectURL(audioFile);
  const audio = $("#sampleAudio");
  audio.src = state.recordingUrl;
  audio.classList.remove("hidden");
}

/* ============================================================
   EVALUASI
============================================================ */
async function evaluateWavWithModel(wav, word) {
  // Dipakai oleh Latihan Bebas: endpoint /api/evaluate yang sudah ada.
  const form = new FormData();
  form.append("file", wav, "practice.wav");
  form.append("hanzi", String(word.hanzi || ""));
  form.append("pinyin", String(word.pinyin || ""));

  return api("/api/evaluate", {
    method: "POST",
    body: form,
    timeoutMs: EVALUATION_TIMEOUT_MS,
  });
}

async function evaluateExamAnswer(wav, word) {
  // Ujian resmi: backend menilai rekaman dan menentukan benar/salah sendiri.
  const form = new FormData();
  form.append("file", wav, "practice.wav");
  form.append("id_pengguna", String(userId()));
  form.append("id_kata", String(word.id_kata));

  return api(`/api/ujian/${encodeURIComponent(session.session_id)}/jawab`, {
    method: "POST",
    body: form,
    timeoutMs: EVALUATION_TIMEOUT_MS,
  });
}

function resolveEvaluationStatus(modelResult) {
  const value = String(modelResult?.status ?? "").trim().toLowerCase();
  if (value === "correct") return "correct";
  if (value === "incorrect") return "incorrect";
  return "pending";
}

function describeSyllables(modelResult, word) {
  const syllables = Array.isArray(modelResult?.syllables) ? modelResult.syllables : [];

  return syllables
    .map((item) => {
      const hanzi = String(item.hanzi || word.hanzi || "Suku kata");
      const pronunciationWrong = item.gop_status === "incorrect";
      const toneWrong = item.got_status === "incorrect";

      if (pronunciationWrong && toneWrong) return `${hanzi}: pelafalan dan nada salah`;
      if (pronunciationWrong) return `${hanzi}: pelafalan salah`;
      if (toneWrong) return `${hanzi}: nada salah`;
      if (item.status === "correct" || (item.gop_status === "correct" && item.got_status === "correct")) {
        return `${hanzi}: pelafalan dan nada tepat`;
      }
      if (item.status === "incorrect") return `${hanzi}: ada kesalahan, tetapi jenisnya belum teridentifikasi`;
      return `${hanzi}: belum dapat dinilai`;
    })
    .join(" | ");
}

async function processAudioResult(recordedWav, word, sessionId = state.sessionId) {
  let modelResult;
  let evaluationStatus;
  let outcome = null;

  if (phase === "free") {
    modelResult = await evaluateWavWithModel(recordedWav, word);
    evaluationStatus = resolveEvaluationStatus(modelResult);
  } else {
    outcome = await evaluateExamAnswer(recordedWav, word);
    modelResult = outcome.hasil_evaluasi;
    evaluationStatus = outcome.status === "correct" ? "correct" : "incorrect";
  }

  if (sessionId !== state.sessionId) return;

  const statusText = {
    correct: "Tepat",
    incorrect: "Tidak Tepat",
    pending: "Belum Dinilai",
  }[evaluationStatus];

  phaseDone += 1;
  state.testCount += 1;
  answeredIds.add(word.id_kata);

  state.testResults.push({
    number: state.testResults.length + 1,
    phase,
    wordId: word.id_kata,
    hanzi: word.hanzi,
    pinyin: normalizeNFC(word.pinyin),
    status: evaluationStatus,
    scoreText: describeSyllables(modelResult, word) || "Rincian pelafalan atau nada belum tersedia dari model.",
    score: Number(modelResult.score || 0),
  });

  if (outcome) {
    progress = outcome.progres;
    updateExamStatus();
  }
  updateTestProgress();

  toast(
    `Soal ${phaseDone} dari ${phaseTotal} selesai (${statusText.toLowerCase()}).`,
    evaluationStatus === "incorrect",
  );

  if (outcome?.notif_minimum) {
    toast(
      phase === "bonus"
        ? "Selamat! Kamu sudah mencapai nilai minimum 60%. Selesaikan seluruh soal bonus yang sedang berjalan."
        : "Selamat! Kamu sudah mencapai nilai minimum 60%. Silakan lanjutkan latihan hingga seluruh soal selesai.",
    );
  }

  if (phase === "free") {
    if (phaseDone >= phaseTotal) {
      finishFree();
      return;
    }
  } else {
    if (outcome.aksi_berikutnya === "hasil") {
      await finalizeExam(sessionId);
      return;
    }
    if (outcome.aksi_berikutnya === "tawaran_bonus") {
      showBonusOffer();
      return;
    }
  }

  goToNextUnanswered();
  renderWord();
  setRecordState("Siap merekam");
}

function getUserMediaWithTimeout(constraints, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    let settled = false;

    const timeoutId = window.setTimeout(() => {
      settled = true;
      reject(
        new Error(
          "Permintaan akses mikrofon terlalu lama. Periksa izin mikrofon browser lalu coba lagi.",
        ),
      );
    }, timeoutMs);

    navigator.mediaDevices
      .getUserMedia(constraints)
      .then((stream) => {
        window.clearTimeout(timeoutId);
        if (settled) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        settled = true;
        resolve(stream);
      })
      .catch((error) => {
        window.clearTimeout(timeoutId);
        if (settled) return;
        settled = true;

        if (error?.name === "NotAllowedError" || error?.name === "PermissionDeniedError") {
          reject(new Error("Akses mikrofon ditolak. Izinkan mikrofon untuk situs ini."));
        } else if (error?.name === "NotFoundError") {
          reject(new Error("Mikrofon tidak ditemukan. Periksa perangkat input audio."));
        } else {
          reject(error);
        }
      });
  });
}

async function stopRecordingAndProcess() {
  if (!state.recording || state.busy) return;

  const sessionId = state.sessionId;
  state.busy = true;
  state.recording = false;
  setRecordingControls("processing");

  const rate = state.sampleRate;
  const chunks = state.samples;
  state.samples = [];
  setRecordState("Menyiapkan audio untuk penilaian…");

  try {
    await cleanupAudio();
    if (sessionId !== state.sessionId) return;

    const totalSamples = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
    if (!totalSamples) {
      throw new Error("Tidak ada audio yang terekam. Coba rekam ulang.");
    }

    const merged = new Float32Array(totalSamples);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }

    const wav = encodeWav(downsample(merged, rate, 16000), 16000);
    const word = currentWord();
    if (!word) throw new Error("Kata acuan tidak tersedia.");
    if (sessionId !== state.sessionId) return;

    setAudioPreview(wav);
    setRecordState("Menilai rekaman…");
    await processAudioResult(wav, word, sessionId);
  } catch (error) {
    if (sessionId === state.sessionId) {
      toast(error.message || "Audio gagal diproses.", true);
      setRecordState("Siap merekam");
    }
  } finally {
    if (sessionId === state.sessionId) {
      state.busy = false;
      setRecordingControls("ready");
    }
  }
}

/* ============================================================
   INISIALISASI HALAMAN
============================================================ */
export async function initPracticePage() {
  $("#prevWord").addEventListener("click", () => {
    if (state.wordIndex > 0) {
      state.wordIndex--;
      renderWord();
    }
  });

  $("#nextWord").addEventListener("click", () => {
    if (state.wordIndex < state.words.length - 1) {
      state.wordIndex++;
      renderWord();
    }
  });

  // Text-to-Speech menggunakan suara Mandarin yang tersedia di browser/perangkat.
  $("#listenBtn").addEventListener("click", () => {
    const word = currentWord();
    if (!word) return toast("Tidak ada kata yang dapat diputar.", true);

    if (!("speechSynthesis" in window) || !("SpeechSynthesisUtterance" in window)) {
      return toast("Fitur suara tidak tersedia di browser atau perangkat ini.", true);
    }

    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(word.hanzi);
    utterance.lang = "zh-CN";
    utterance.rate = 0.82;

    const voices = window.speechSynthesis.getVoices();
    const chineseVoice = voices.find((voice) => /^zh(-|_|$)/i.test(voice.lang));
    if (chineseVoice) utterance.voice = chineseVoice;

    utterance.onerror = () => {
      toast("Suara Mandarin tidak tersedia di perangkat ini.", true);
    };

    window.speechSynthesis.speak(utterance);
  });

  $("#recordBtn").addEventListener("click", async () => {
    if (state.recording) {
      await stopRecordingAndProcess();
      return;
    }

    if (state.busy || state.requestingRecording) return;

    if (finalized || offerPending || phase === "idle" || phaseDone >= phaseTotal) {
      return toast("Tidak ada soal aktif. Mulai sesi baru atau pilih tindakan yang tersedia.", true);
    }
    if (!currentWord()) return toast("Tidak ada kata untuk direkam.", true);
    if (answeredIds.has(currentWord().id_kata)) {
      return toast("Kata ini sudah dijawab. Pilih kata berikutnya.", true);
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      return toast("Browser tidak mendukung perekaman mikrofon.", true);
    }

    const sessionId = state.sessionId;
    state.requestingRecording = true;
    setRecordingControls("requesting");
    setRecordState("Meminta akses mikrofon…");

    try {
      const stream = await getUserMediaWithTimeout(
        {
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        },
        30000,
      );

      if (sessionId !== state.sessionId) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }

      state.mediaStream = stream;
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) throw new Error("Browser tidak mendukung perekaman audio.");

      state.audioContext = new AudioCtx();
      await state.audioContext.resume();
      if (sessionId !== state.sessionId) {
        await cleanupAudio();
        return;
      }

      state.sampleRate = state.audioContext.sampleRate;
      state.samples = [];
      state.source = state.audioContext.createMediaStreamSource(state.mediaStream);
      state.processor = state.audioContext.createScriptProcessor(4096, 1, 1);

      state.processor.onaudioprocess = (event) => {
        if (state.recording && sessionId === state.sessionId) {
          state.samples.push(new Float32Array(event.inputBuffer.getChannelData(0)));
        }
      };

      const mute = state.audioContext.createGain();
      mute.gain.value = 0;
      state.source.connect(state.processor);
      state.processor.connect(mute);
      mute.connect(state.audioContext.destination);

      state.recording = true;
      setRecordingControls("recording");
      setRecordState(`Merekam ${phaseLabel().toLowerCase()} ${phaseDone + 1} dari ${phaseTotal}…`, true);
      toast("Perekaman dimulai.");
    } catch (error) {
      if (sessionId === state.sessionId) {
        state.recording = false;
        await cleanupAudio();
        toast(error.message || "Tidak dapat mengakses mikrofon.", true);
        setRecordState("Siap merekam");
      }
    } finally {
      if (sessionId === state.sessionId) {
        state.requestingRecording = false;
        if (!state.recording && !state.busy) {
          setRecordingControls("ready");
        }
      }
    }
  });

  $("#repeatBtn").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    if (button.dataset.restarting === "true") return;

    button.dataset.restarting = "true";
    button.disabled = true;

    try {
      if (mode === "exam") {
        await startExam(state.levelId || 1);
      } else {
        await prepareSessionUi();
        updateModeUi();
        renderLevels();
        updateFreeHint();
        renderWord();
      }
    } finally {
      window.setTimeout(() => {
        button.dataset.restarting = "false";
        button.disabled = false;
      }, 300);
    }
  });

  function finishPracticeAndContinue() {
    if (!finalized) {
      toast(
        offerPending
          ? "Pilih Ambil Soal Bonus atau Selesai Tanpa Bonus terlebih dahulu."
          : `Selesaikan seluruh soal terlebih dahulu (${phaseDone}/${phaseTotal}).`,
        true,
      );
      return;
    }

    if (state.busy) {
      toast("Sedang memproses tes terakhir. Tunggu sampai hasil muncul.", true);
      return;
    }

    if (mode === "free") {
      navigate("home");
      return;
    }

    sessionStorage.setItem(FLASH_MESSAGE_KEY, "Ujian selesai. Riwayat latihan dibuka.");
    navigate("history");
  }

  $("#finishBtn").addEventListener("click", finishPracticeAndContinue);
  $("#finishPracticeBtn").addEventListener("click", finishPracticeAndContinue);

  $("#chooseLevelBtn")?.addEventListener("click", async () => {
    await prepareSessionUi();
    try {
      await loadLevelProgress();
    } catch (error) {
      toast(error.message, true);
    }
    updateModeUi();
    renderLevels();
    renderWord();
    $("#levelPicker")?.scrollIntoView({ behavior: "smooth", block: "center" });
  });

  $("#modeExamBtn").addEventListener("click", () => switchMode("exam"));
  $("#modeFreeBtn").addEventListener("click", () => switchMode("free"));

  $("#freeCountSelect").addEventListener("change", (event) => {
    $("#freeCountCustom").classList.toggle("hidden", event.target.value !== "custom");
  });
  $("#startFreeBtn").addEventListener("click", startFree);

  // Mulai halaman: muat status level dari backend lalu mulai ujian level pertama yang terbuka.
  try {
    await loadLevelProgress();
  } catch (error) {
    toast(error.message, true);
  }

  updateModeUi();
  const first = levelRows.find((row) => !row.terkunci) || levelRows[0];
  state.levelId = first ? Number(first.id_level) : null;
  renderLevels();

  if (state.levelId) {
    await startExam(state.levelId);
  } else {
    renderWord();
  }
}
