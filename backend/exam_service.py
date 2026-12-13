"""Logika ujian resmi 3 level HSK (50/100/150 soal), passing grade 60%, bonus, dan pembukaan level.

Modul ini TIDAK mengubah database. Status kelulusan dibaca dari tabel riwayat_latihan yang sudah ada,
dengan aturan penanda ujian resmi:
    jumlah_tepat + jumlah_kurang_tepat == total soal ujian level tersebut (50 / 100 / 150)
    LULUS jika jumlah_tepat (= kredit kelulusan) >= ceil(60% x total)
Baris riwayat lama (total 10/20/30 dan seterusnya) tetap tersimpan tetapi tidak dihitung sebagai ujian resmi.
"""
from __future__ import annotations

import random
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field

PASSING_PERCENT = 60
EXAM_TOTALS = {1: 50, 2: 100, 3: 150}
SESSION_TTL_SECONDS = 6 * 60 * 60


class ExamError(Exception):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def min_correct_for(total: int) -> int:
    """Pembulatan ke atas: ceil(total x 60 / 100) memakai aritmetika bilangan bulat."""
    return -(-total * PASSING_PERCENT // 100)


def pct(correct: int, total: int) -> float:
    return round(correct * 100 / total, 2) if total else 0.0


# ----------------------------------------------------------------------------
# Akses database (hanya membaca tabel yang sudah ada)
# ----------------------------------------------------------------------------
def level_status(db, id_pengguna: int) -> dict[int, dict]:
    from sqlalchemy import func, select
    from .models import KataAcuan, RiwayatLatihan

    rows = db.execute(
        select(
            RiwayatLatihan.id_level,
            RiwayatLatihan.jumlah_tepat,
            RiwayatLatihan.jumlah_kurang_tepat,
            RiwayatLatihan.skor_akhir,
        ).where(
            RiwayatLatihan.id_pengguna == id_pengguna,
            RiwayatLatihan.id_level.in_(list(EXAM_TOTALS)),
        )
    ).all()

    passed: set[int] = set()
    best: dict[int, float] = {}
    for level_id, ok, bad, score in rows:
        total = EXAM_TOTALS[int(level_id)]
        if int(ok) + int(bad) != total:
            continue  # bukan baris ujian resmi
        best[int(level_id)] = max(best.get(int(level_id), 0.0), float(score))
        if int(ok) >= min_correct_for(total):
            passed.add(int(level_id))

    counts = dict(
        db.execute(
            select(KataAcuan.id_level, func.count(func.distinct(KataAcuan.hanzi)))
            .where(KataAcuan.id_level.in_(list(EXAM_TOTALS)))
            .group_by(KataAcuan.id_level)
        ).all()
    )

    result: dict[int, dict] = {}
    for level_id, total in EXAM_TOTALS.items():
        result[level_id] = {
            "id_level": level_id,
            "total": total,
            "minimal_benar": min_correct_for(total),
            "lulus": level_id in passed,
            "terbuka": level_id == 1 or (level_id - 1) in passed,
            "nilai_terbaik": best.get(level_id),
            "kata_tersedia": int(counts.get(level_id, 0)),
        }
    return result


def all_levels_passed(status: dict[int, dict]) -> bool:
    return all(status[level_id]["lulus"] for level_id in EXAM_TOTALS)


def fetch_bank(db, id_level: int) -> dict[int, dict]:
    """Bank kosakata HANYA dari id_level yang diminta; hindari Hanzi yang sama dua kali."""
    from sqlalchemy import select
    from .models import KataAcuan

    rows = db.scalars(
        select(KataAcuan).where(KataAcuan.id_level == id_level).order_by(KataAcuan.id_kata)
    ).all()
    bank: dict[int, dict] = {}
    seen_hanzi: set[str] = set()
    for row in rows:
        hanzi = str(row.hanzi).strip()
        if hanzi in seen_hanzi:
            continue
        seen_hanzi.add(hanzi)
        bank[int(row.id_kata)] = {
            "id_kata": int(row.id_kata),
            "hanzi": hanzi,
            "pinyin": str(row.pinyin).strip(),
        }
    return bank


# ----------------------------------------------------------------------------
# Sesi ujian (disimpan di memori backend, bukan di database)
# ----------------------------------------------------------------------------
@dataclass
class ExamSession:
    session_id: str
    id_pengguna: int
    id_level: int
    total: int
    min_correct: int
    bank: dict
    main_ids: list
    main_results: dict = field(default_factory=dict)
    bonus_groups: list = field(default_factory=list)
    minimum_notified: bool = False
    saved: bool = False
    created_at: float = field(default_factory=time.time)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    # ---- hitungan ----
    @property
    def main_complete(self) -> bool:
        return len(self.main_results) >= self.total

    def active_group(self):
        if self.bonus_groups:
            group = self.bonus_groups[-1]
            if len(group["results"]) < len(group["ids"]):
                return group
        return None

    def counts(self) -> dict:
        main_ok = sum(1 for v in self.main_results.values() if v)
        bonus_ok = sum(1 for g in self.bonus_groups for v in g["results"].values() if v)
        bonus_answered = sum(len(g["results"]) for g in self.bonus_groups)
        bonus_total = sum(len(g["ids"]) for g in self.bonus_groups)
        credit = min(self.total, main_ok + bonus_ok)
        return {
            "main_ok": main_ok,
            "bonus_ok": bonus_ok,
            "bonus_answered": bonus_answered,
            "bonus_total": bonus_total,
            "credit": credit,
        }

    def phase(self) -> str:
        if not self.main_complete:
            return "utama"
        if self.active_group() is not None:
            return "bonus"
        return "menunggu"

    def progress(self) -> dict:
        c = self.counts()
        shortage = max(0, self.min_correct - c["credit"])
        return {
            "fase": self.phase(),
            "total_soal": self.total,
            "minimal_benar": self.min_correct,
            "passing_grade": PASSING_PERCENT,
            "dijawab_utama": len(self.main_results),
            "benar_utama": c["main_ok"],
            "nilai_utama": pct(c["main_ok"], self.total),
            "jumlah_bonus": c["bonus_total"],
            "dijawab_bonus": c["bonus_answered"],
            "benar_bonus": c["bonus_ok"],
            "kredit": c["credit"],
            "kekurangan": shortage,
            "mencapai_minimum": shortage == 0,
        }

    # ---- soal ----
    def public_question(self, id_kata: int) -> dict:
        word = self.bank[id_kata]
        return {"id_kata": word["id_kata"], "hanzi": word["hanzi"], "pinyin": word["pinyin"]}

    def main_questions(self) -> list:
        return [self.public_question(i) for i in self.main_ids]

    def check_can_answer(self, id_kata: int) -> dict:
        with self.lock:
            if not self.main_complete:
                if id_kata not in self.main_ids:
                    raise ExamError("Kata ini bukan bagian dari soal ujian yang sedang berjalan.", 422)
                if id_kata in self.main_results:
                    raise ExamError("Soal ini sudah dijawab.", 409)
            else:
                group = self.active_group()
                if group is None:
                    raise ExamError("Tidak ada soal aktif. Ambil soal bonus atau selesaikan ujian.", 409)
                if id_kata not in group["ids"]:
                    raise ExamError("Kata ini bukan bagian dari kelompok soal bonus yang sedang berjalan.", 422)
                if id_kata in group["results"]:
                    raise ExamError("Soal ini sudah dijawab.", 409)
            return self.bank[id_kata]

    def record_answer(self, id_kata: int, correct: bool) -> dict:
        with self.lock:
            self.check_can_answer(id_kata)
            if not self.main_complete:
                self.main_results[id_kata] = bool(correct)
                phase_done = self.main_complete
            else:
                group = self.active_group()
                group["results"][id_kata] = bool(correct)
                phase_done = len(group["results"]) >= len(group["ids"])

            progress = self.progress()
            notif = False
            if progress["mencapai_minimum"] and not self.minimum_notified:
                self.minimum_notified = True
                notif = True

            if not phase_done:
                action = "lanjut"
            elif progress["mencapai_minimum"]:
                action = "hasil"
            else:
                action = "tawaran_bonus"

            return {
                "progres": progress,
                "notif_minimum": notif,
                "aksi_berikutnya": action,
            }

    def make_bonus_group(self) -> dict:
        with self.lock:
            if not self.main_complete:
                raise ExamError("Selesaikan seluruh soal ujian utama terlebih dahulu.", 409)
            if self.active_group() is not None:
                raise ExamError("Kelompok soal bonus sebelumnya belum selesai.", 409)
            progress = self.progress()
            size = progress["kekurangan"]
            if size <= 0:
                raise ExamError("Nilai minimum 60% sudah tercapai, soal bonus tidak diperlukan.", 409)

            used = Counter(i for g in self.bonus_groups for i in g["ids"])
            wrong = [i for i, ok in self.main_results.items() if not ok]
            for g in self.bonus_groups:
                wrong += [i for i, ok in g["results"].items() if not ok]
            wrong = list(dict.fromkeys(wrong))
            random.shuffle(wrong)
            wrong.sort(key=lambda i: used[i])  # yang paling jarang dipakai di bonus lebih dulu
            chosen = wrong[:size]

            need = size - len(chosen)
            if need > 0:
                fresh = [i for i in self.bank if i not in self.main_results and i not in used and i not in chosen]
                random.shuffle(fresh)
                chosen += fresh[:need]
            need = size - len(chosen)
            if need > 0:
                rest = [i for i in self.bank if i not in chosen]
                random.shuffle(rest)
                chosen += rest[:need]
            if len(chosen) < size:
                raise ExamError("Kosakata level ini tidak cukup untuk membuat soal bonus.", 409)

            random.shuffle(chosen)
            self.bonus_groups.append({"ids": chosen, "results": {}})
            return {
                "kelompok_ke": len(self.bonus_groups),
                "jumlah": len(chosen),
                "soal": [self.public_question(i) for i in chosen],
                "progres": self.progress(),
            }

    def summary(self) -> dict:
        with self.lock:
            if not self.main_complete:
                raise ExamError("Ujian utama belum selesai.", 409)
            if self.active_group() is not None:
                raise ExamError("Kelompok soal bonus yang sedang berjalan belum selesai.", 409)
            c = self.counts()
            final_pct = pct(c["credit"], self.total)
            return {
                "id_level": self.id_level,
                "total_soal": self.total,
                "minimal_benar": self.min_correct,
                "benar_utama": c["main_ok"],
                "nilai_utama": pct(c["main_ok"], self.total),
                "total_bonus": c["bonus_total"],
                "benar_bonus": c["bonus_ok"],
                "kredit_bonus": c["credit"] - c["main_ok"],
                "kredit_kelulusan": c["credit"],
                "nilai_kelulusan": final_pct,
                "lulus": c["credit"] >= self.min_correct,
                "kekurangan": max(0, self.min_correct - c["credit"]),
            }


_SESSIONS: dict[str, ExamSession] = {}
_SESSIONS_LOCK = threading.Lock()


def _purge_expired() -> None:
    now = time.time()
    for sid in [k for k, s in _SESSIONS.items() if now - s.created_at > SESSION_TTL_SECONDS]:
        _SESSIONS.pop(sid, None)


def create_session(id_pengguna: int, id_level: int, bank: dict) -> ExamSession:
    total = EXAM_TOTALS[id_level]
    if len(bank) < total:
        raise ExamError(
            f"Kosakata Level {id_level} belum mencukupi: dibutuhkan {total} kata unik, "
            f"tetapi tabel kata_acuan (id_level={id_level}) hanya memiliki {len(bank)}. "
            "Lengkapi data kosakata terlebih dahulu.",
            409,
        )
    session = ExamSession(
        session_id=uuid.uuid4().hex,
        id_pengguna=id_pengguna,
        id_level=id_level,
        total=total,
        min_correct=min_correct_for(total),
        bank=bank,
        main_ids=random.sample(list(bank), total),
    )
    with _SESSIONS_LOCK:
        _purge_expired()
        _SESSIONS[session.session_id] = session
    return session


def get_session(session_id: str) -> ExamSession | None:
    with _SESSIONS_LOCK:
        _purge_expired()
        return _SESSIONS.get(session_id)
