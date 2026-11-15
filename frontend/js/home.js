import { $, api, state } from "./utils.js";

function setText(selector, value) {
  const node = $(selector);
  if (node) node.textContent = String(value);
}

export async function loadStats() {
  if (!state.user?.id_pengguna) return;

  // Elemen statistik hanya ada di halaman beranda.
  if (!$("#statSessions") && !$("#statCorrect") && !$("#statBest")) return;

  try {
    const rows = await api(
      `/api/riwayat-latihan/pengguna/${encodeURIComponent(state.user.id_pengguna)}?limit=200&offset=0`,
    );

    const list = Array.isArray(rows) ? rows : [];

    setText("#statSessions", list.length);

    setText(
      "#statCorrect",
      list.reduce((total, row) => total + Number(row.jumlah_tepat || 0), 0),
    );

    const scores = list
      .map((row) => Number(row.skor_akhir || 0))
      .filter(Number.isFinite);

    setText("#statBest", scores.length ? Math.max(...scores).toFixed(0) : "—");
  } catch (error) {
    console.warn("Tidak dapat memuat statistik:", error.message);
  }
}

export async function initHomePage() {
  await loadStats();
}
