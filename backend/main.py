from decimal import Decimal
from io import BytesIO
import logging
import os
import random
import re
from pathlib import Path
import tempfile
from typing import Annotated

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from . import exam_service, translator_service
from .database import get_db
from .models import KataAcuan, LevelLatihan, Pengguna, RiwayatLatihan
from .schemas import (
    KataAcuanOut,
    LevelLatihanOut,
    PenggunaLogin,
    PenggunaOut,
    PenggunaRegister,
    RiwayatLatihanCreate,
    RiwayatLatihanOut,
)

app = FastAPI(
    title="Backend Mandarin Pronunciation",
    description="REST API Python yang terhubung ke database MySQL mandarin_pronunciation.",
    version="1.1.0",
)

# Konfigurasi CORS Middleware agar FastAPI menerima request dari Ngrok/Frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["ngrok-skip-browser-warning", "*"],
)

DbSession = Annotated[Session, Depends(get_db)]

PROJECT_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = PROJECT_DIR / "frontend"
logger = logging.getLogger("mandarin_lab")


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class EmailUpdateRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Format email tidak valid")
        return value


class DirectPasswordResetRequest(BaseModel):
    """Permintaan reset lokal melalui email terdaftar dan password baru.

    Email saja bukan bukti kepemilikan akun. Endpoint ini hanya untuk demo lokal.
    """
    email: str = Field(min_length=5, max_length=255)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.strip().lower()
        if "@" not in value or "." not in value.rsplit("@", 1)[-1]:
            raise ValueError("Format email tidak valid")
        return value


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)


# ---- model request baru: ujian bertingkat dan penerjemah ----
class UjianMulaiRequest(BaseModel):
    id_pengguna: int = Field(gt=0)
    id_level: int = Field(gt=0)


class UjianPenggunaRequest(BaseModel):
    id_pengguna: int = Field(gt=0)


class TerjemahRequest(BaseModel):
    hanzi: str = Field(min_length=1, max_length=40)

    @field_validator("hanzi")
    @classmethod
    def only_hanzi(cls, value: str) -> str:
        value = value.strip()
        if not value or not re.fullmatch(r"[\u4e00-\u9fff]+", value):
            raise ValueError("Teks harus berisi karakter Hanzi saja")
        return value


@app.get("/", tags=["Frontend"], include_in_schema=False)
def root():
    """Serve the single-page frontend from the same FastAPI origin."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    # Hilangkan request 404 ikon tab jika belum ada favicon khusus.
    return Response(status_code=204)


@app.get("/health", tags=["Status"])
def health(db: DbSession):
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected", "name": "mandarin_pronunciation"}
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Database MySQL tidak dapat dihubungi. Periksa .env dan server MySQL.") from exc


# -------------------- PENGGUNA --------------------
@app.post("/api/pengguna/register", response_model=PenggunaOut, status_code=status.HTTP_201_CREATED, tags=["Pengguna"])
def register(data: PenggunaRegister, db: DbSession):
    email = data.email
    existing = db.scalar(select(Pengguna).where(Pengguna.email == email))
    if existing:
        raise HTTPException(status_code=409, detail="Email sudah terdaftar")

    pengguna = Pengguna(
        nama_pengguna=data.nama_pengguna,
        email=email,
        kata_sandi=data.kata_sandi,
    )
    db.add(pengguna)
    try:
        db.commit()
        db.refresh(pengguna)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email sudah terdaftar") from exc
    return pengguna


@app.post("/api/pengguna/login", tags=["Pengguna"])
def login(data: PenggunaLogin, db: DbSession):
    pengguna = db.scalar(select(Pengguna).where(func.lower(Pengguna.email) == data.email))
    if not pengguna or data.kata_sandi != pengguna.kata_sandi:
        raise HTTPException(status_code=401, detail="Email atau kata sandi salah")

    return {
        "message": "Login berhasil",
        "pengguna": PenggunaOut.model_validate(pengguna),
    }


@app.get("/api/pengguna/{id_pengguna}", response_model=PenggunaOut, tags=["Pengguna"])
def get_pengguna(id_pengguna: int, db: DbSession):
    pengguna = db.get(Pengguna, id_pengguna)
    if not pengguna:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")
    return pengguna


@app.put("/api/pengguna/{id_pengguna}/email", tags=["Pengguna"])
def update_pengguna_email(id_pengguna: int, data: EmailUpdateRequest, db: DbSession):
    """Perbarui email pada satu-satunya tabel akun: pengguna."""
    pengguna = db.get(Pengguna, id_pengguna)
    if not pengguna:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")

    existing = db.scalar(
        select(Pengguna).where(
            func.lower(Pengguna.email) == data.email,
            Pengguna.id_pengguna != id_pengguna,
        )
    )
    if existing:
        raise HTTPException(status_code=409, detail="Email sudah digunakan akun lain")

    pengguna.email = data.email
    try:
        db.commit()
        db.refresh(pengguna)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email sudah digunakan akun lain") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Gagal memperbarui email pengguna %s", id_pengguna)
        if os.getenv("APP_ENV", "development").strip().lower() != "production":
            detail = f"Email gagal diperbarui: {getattr(exc, 'orig', exc)}"
        else:
            detail = "Email gagal diperbarui karena kesalahan database. Periksa log server."
        raise HTTPException(status_code=500, detail=detail) from exc

    return {
        "message": "Email berhasil diperbarui",
        "pengguna": PenggunaOut.model_validate(pengguna),
    }


@app.post("/api/pengguna/{id_pengguna}/ubah-password", tags=["Pengguna"])
def change_password(id_pengguna: int, data: PasswordChangeRequest, db: DbSession):
    """Ubah password akun yang sedang digunakan (mode demo lokal)."""
    pengguna = db.get(Pengguna, id_pengguna)
    if not pengguna:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")

    if data.current_password != pengguna.kata_sandi:
        raise HTTPException(status_code=400, detail="Password saat ini tidak sesuai")

    pengguna.kata_sandi = data.new_password
    try:
        db.commit()
        db.refresh(pengguna)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Gagal memperbarui password pengguna %s", id_pengguna)
        if os.getenv("APP_ENV", "development").strip().lower() != "production":
            detail = f"Password gagal diperbarui: {getattr(exc, 'orig', exc)}"
        else:
            detail = "Password gagal diperbarui karena kesalahan database. Periksa log server."
        raise HTTPException(status_code=500, detail=detail) from exc

    return {"message": "Password berhasil diperbarui"}


@app.post("/api/pengguna/reset-password-by-email", tags=["Pengguna"])
def reset_password_by_email(data: DirectPasswordResetRequest, db: DbSession):
    """Ubah password dengan mencocokkan email (mode demo lokal)."""
    pengguna = db.scalar(select(Pengguna).where(func.lower(Pengguna.email) == data.email))
    if not pengguna:
        raise HTTPException(
            status_code=404,
            detail="Email tidak ditemukan. Periksa email akun.",
        )

    pengguna.kata_sandi = data.new_password
    try:
        db.commit()
        db.refresh(pengguna)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Gagal memperbarui password melalui email")
        raise HTTPException(
            status_code=500,
            detail="Password gagal diperbarui",
        ) from exc

    return {"message": "Password berhasil diubah. Silakan login kembali."}


@app.post("/api/tts", tags=["Audio"], response_class=StreamingResponse)
def text_to_speech(data: TTSRequest):
    """Return Mandarin sample speech as an in-memory MP3 stream (gTTS needs internet)."""
    try:
        from gtts import gTTS
        audio_buffer = BytesIO()
        gTTS(text=data.text, lang="zh-cn").write_to_fp(audio_buffer)
        audio_buffer.seek(0)
        return StreamingResponse(
            audio_buffer,
            media_type="audio/mpeg",
            headers={"Content-Disposition": "inline; filename=mandarin-sample.mp3", "Cache-Control": "no-store"},
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Layanan TTS tidak dapat dihubungi. Periksa koneksi internet atau gunakan fallback suara browser.",
        ) from exc


# -------------------- EVALUASI AUDIO DNN-HMM + GOP/GOT --------------------
_pronunciation_scorer = None


def _get_pronunciation_scorer():
    """Load the trained model lazily so the rest of the application can start without model weights."""
    global _pronunciation_scorer
    if _pronunciation_scorer is None:
        from .pronunciation_service import PronunciationService
        model_dir = Path(os.getenv("CAPT_MODEL_DIR", str(Path(__file__).resolve().parent / "model")))
        model_path = Path(os.getenv("CAPT_MODEL_PATH", str(model_dir / "mandarin_hybrid_dnn_hmm_final.pt")))
        lexicon_path = Path(os.getenv("CAPT_PINYIN_LEXICON_PATH", str(model_dir / "pinyin2phone.tone.txt")))
        thresholds_path = Path(os.getenv("CAPT_THRESHOLDS_PATH", str(model_dir / "thresholds.json")))
        _pronunciation_scorer = PronunciationService(model_path, lexicon_path, thresholds_path)
    return _pronunciation_scorer


@app.get("/api/evaluate/health", tags=["Evaluasi Model"])
def evaluate_model_health():
    """Check whether deployment files exist; does not claim that quality is validated."""
    model_dir = Path(os.getenv("CAPT_MODEL_DIR", str(Path(__file__).resolve().parent / "model")))
    model_path = Path(os.getenv("CAPT_MODEL_PATH", str(model_dir / "mandarin_hybrid_dnn_hmm_final.pt")))
    lexicon_path = Path(os.getenv("CAPT_PINYIN_LEXICON_PATH", str(model_dir / "pinyin2phone.tone.txt")))
    ready = model_path.is_file() and lexicon_path.is_file()
    return {
        "status": "ready" if ready else "model_artifacts_missing",
        "model_package_found": model_path.is_file(),
        "pinyin_lexicon_found": lexicon_path.is_file(),
        "model_package_path": str(model_path),
        "note": "Kesiapan file tidak sama dengan validasi akurasi model.",
    }


async def _score_upload(file: UploadFile, hanzi: str, pinyin: str) -> dict:
    """Pipeline evaluasi yang SAMA untuk /api/evaluate dan ujian resmi (tidak diubah, hanya dipakai bersama)."""
    filename = (file.filename or "recording.wav").lower()
    if not filename.endswith(".wav"):
        raise HTTPException(status_code=415, detail="Audio harus dikirim sebagai file WAV PCM.")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File audio kosong.")
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Ukuran audio maksimal 15 MB.")

    tmp_path = None
    try:
        try:
            scorer = _get_pronunciation_scorer()
        except ImportError as exc:
            raise HTTPException(status_code=503, detail="Dependensi ML belum terpasang. Jalankan pip install -r requirements-ml.txt.") from exc
        except Exception as exc:
            logger.exception("Model GOP/GOT belum siap")
            message = str(exc) if isinstance(exc, (FileNotFoundError, RuntimeError, ValueError)) else "Model belum siap. Periksa artefak deployment."
            raise HTTPException(status_code=503, detail=message) from exc

        with tempfile.NamedTemporaryFile(prefix="mandarin_eval_", suffix=".wav", delete=False) as handle:
            handle.write(raw)
            tmp_path = Path(handle.name)
        return scorer.score(tmp_path, hanzi, pinyin)
    except HTTPException:
        raise
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Evaluasi audio gagal")
        raise HTTPException(status_code=500, detail="Evaluasi audio gagal. Periksa log backend untuk detail teknis.") from exc
    finally:
        try:
            await file.close()
        except Exception:
            pass
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                logger.warning("Temporary audio tidak bisa dihapus: %s", tmp_path)


@app.post("/api/evaluate", tags=["Evaluasi Model"])
async def evaluate_pronunciation_audio(
    file: UploadFile = File(...),
    hanzi: str = Form(..., min_length=1, max_length=100),
    pinyin: str = Form(..., min_length=1, max_length=300),
):
    """Evaluate a single recorded WAV against reference Hanzi/Pinyin using the trained DNN-HMM + GOP/GOT bundle."""
    return await _score_upload(file, hanzi, pinyin)


# -------------------- LEVEL LATIHAN --------------------
@app.get("/api/level-latihan", response_model=list[LevelLatihanOut], tags=["Level Latihan"])
def list_level(db: DbSession):
    return list(db.scalars(select(LevelLatihan).order_by(LevelLatihan.id_level)).all())


@app.get("/api/level-latihan/{id_level}", response_model=LevelLatihanOut, tags=["Level Latihan"])
def get_level(id_level: int, db: DbSession):
    level = db.get(LevelLatihan, id_level)
    if not level:
        raise HTTPException(status_code=404, detail="Level latihan tidak ditemukan")
    return level


# -------------------- KATA ACUAN --------------------
@app.get("/api/kata-acuan", response_model=list[KataAcuanOut], tags=["Kata Acuan"])
def list_kata_acuan(
    db: DbSession,
    id_level: int | None = Query(default=None, gt=0),
    q: str | None = Query(default=None, max_length=200, description="Cari berdasarkan Hanzi atau Pinyin"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    stmt = select(KataAcuan)
    if id_level is not None:
        stmt = stmt.where(KataAcuan.id_level == id_level)
    if q and q.strip():
        keyword = f"%{q.strip()}%"
        stmt = stmt.where(or_(KataAcuan.hanzi.like(keyword), KataAcuan.pinyin.like(keyword)))
    stmt = stmt.order_by(KataAcuan.id_kata).offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@app.get("/api/kata-acuan/acak/{id_level}", response_model=list[KataAcuanOut], tags=["Kata Acuan"])
def random_kata_acuan(
    id_level: int,
    db: DbSession,
    jumlah: int = Query(default=10, ge=1, le=100),
):
    if not db.get(LevelLatihan, id_level):
        raise HTTPException(status_code=404, detail="Level latihan tidak ditemukan")
    stmt = (
        select(KataAcuan)
        .where(KataAcuan.id_level == id_level)
        .order_by(func.rand())
        .limit(jumlah)
    )
    return list(db.scalars(stmt).all())


@app.get("/api/kata-acuan/{id_kata}", response_model=KataAcuanOut, tags=["Kata Acuan"])
def get_kata_acuan(id_kata: int, db: DbSession):
    kata = db.get(KataAcuan, id_kata)
    if not kata:
        raise HTTPException(status_code=404, detail="Kata acuan tidak ditemukan")
    return kata


# -------------------- RIWAYAT LATIHAN --------------------
@app.post(
    "/api/riwayat-latihan",
    response_model=RiwayatLatihanOut,
    status_code=status.HTTP_201_CREATED,
    tags=["Riwayat Latihan"],
)
def create_riwayat(data: RiwayatLatihanCreate, db: DbSession):
    """Simpan satu ringkasan sesi latihan dan kembalikan baris yang sudah tersimpan."""
    score = data.skor_akhir
    if score < 0 or score > 100:
        raise HTTPException(status_code=422, detail="Skor harus berada pada rentang 0 sampai 100")
    if data.jumlah_tepat < 0 or data.jumlah_kurang_tepat < 0:
        raise HTTPException(status_code=422, detail="Jumlah jawaban tidak boleh negatif")

    # Baris ujian resmi hanya boleh dibuat oleh alur /api/ujian/... agar kelulusan tidak bisa dipalsukan dari frontend.
    official_total = exam_service.EXAM_TOTALS.get(data.id_level)
    if official_total is not None and data.jumlah_tepat + data.jumlah_kurang_tepat == official_total:
        raise HTTPException(
            status_code=403,
            detail="Hasil ujian resmi hanya dapat disimpan melalui alur ujian di aplikasi.",
        )

    riwayat = RiwayatLatihan(
        id_pengguna=data.id_pengguna,
        id_level=data.id_level,
        skor_akhir=score,
        jumlah_tepat=data.jumlah_tepat,
        jumlah_kurang_tepat=data.jumlah_kurang_tepat,
    )
    try:
        pengguna = db.get(Pengguna, data.id_pengguna)
        if not pengguna:
            raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")

        level = db.get(LevelLatihan, data.id_level)
        if not level:
            raise HTTPException(status_code=404, detail="Level latihan tidak ditemukan")

        db.add(riwayat)
        db.flush()
        db.commit()
        db.refresh(riwayat)
        return riwayat
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        logger.exception("Constraint database menolak riwayat latihan")
        raise HTTPException(
            status_code=400,
            detail="Database menolak riwayat. Periksa ID pengguna, ID level, dan struktur tabel riwayat_latihan.",
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Gagal menyimpan riwayat latihan")
        if os.getenv("APP_ENV", "development").strip().lower() != "production":
            db_message = str(getattr(exc, "orig", exc))
            detail = f"Gagal menyimpan riwayat latihan: {db_message}"
        else:
            detail = "Gagal menyimpan riwayat latihan karena kesalahan database. Periksa log server."
        raise HTTPException(status_code=500, detail=detail) from exc


@app.get("/api/riwayat-latihan/pengguna/{id_pengguna}", response_model=list[RiwayatLatihanOut], tags=["Riwayat Latihan"])
def list_riwayat_pengguna(
    id_pengguna: int,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    if not db.get(Pengguna, id_pengguna):
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")
    stmt = (
        select(RiwayatLatihan)
        .where(RiwayatLatihan.id_pengguna == id_pengguna)
        .order_by(RiwayatLatihan.waktu_latihan.desc(), RiwayatLatihan.id_riwayat.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


@app.get("/api/riwayat-latihan/{id_riwayat}", response_model=RiwayatLatihanOut, tags=["Riwayat Latihan"])
def get_riwayat(id_riwayat: int, db: DbSession):
    riwayat = db.get(RiwayatLatihan, id_riwayat)
    if not riwayat:
        raise HTTPException(status_code=404, detail="Riwayat latihan tidak ditemukan")
    return riwayat


# -------------------- PROGRES LEVEL (status terkunci/terbuka dihitung di backend) --------------------
def _require_user(db: Session, id_pengguna: int) -> Pengguna:
    pengguna = db.get(Pengguna, id_pengguna)
    if not pengguna:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")
    return pengguna


@app.get("/api/progres-level/pengguna/{id_pengguna}", tags=["Progres Level"])
def get_progres_level(id_pengguna: int, db: DbSession):
    _require_user(db, id_pengguna)
    levels = list(db.scalars(select(LevelLatihan).order_by(LevelLatihan.id_level)).all())
    info = exam_service.level_status(db, id_pengguna)
    free_open = exam_service.all_levels_passed(info)

    result = []
    for level in levels:
        item = info.get(int(level.id_level))
        if item is None:
            continue  # level di luar 1-3 tidak memiliki ujian
        result.append({
            "id_level": int(level.id_level),
            "nama_level": level.nama_level,
            "jumlah_soal": item["total"],
            "minimal_benar": item["minimal_benar"],
            "passing_grade": exam_service.PASSING_PERCENT,
            "status_selesai": item["lulus"],
            "terkunci": not item["terbuka"],
            "dapat_diakses": item["terbuka"],
            "nilai_terbaik": item["nilai_terbaik"],
            "jumlah_kata_tersedia": item["kata_tersedia"],
            "latihan_bebas_terbuka": free_open,
        })
    return result


# -------------------- UJIAN RESMI BERTINGKAT --------------------
def _session_or_404(session_id: str, id_pengguna: int) -> exam_service.ExamSession:
    exam = exam_service.get_session(session_id)
    if exam is None or exam.id_pengguna != id_pengguna:
        raise HTTPException(
            status_code=404,
            detail="Sesi ujian tidak ditemukan atau sudah kedaluwarsa. Silakan mulai ujian kembali.",
        )
    return exam


def _raise_exam_error(exc: exam_service.ExamError):
    raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.post("/api/ujian/mulai", tags=["Ujian"])
def mulai_ujian(data: UjianMulaiRequest, db: DbSession):
    _require_user(db, data.id_pengguna)
    if data.id_level not in exam_service.EXAM_TOTALS:
        raise HTTPException(status_code=404, detail="Level ini tidak memiliki ujian resmi.")

    info = exam_service.level_status(db, data.id_pengguna)
    if not info[data.id_level]["terbuka"]:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Level {data.id_level} masih terkunci. Capai nilai minimal "
                f"{exam_service.PASSING_PERCENT}% pada Level {data.id_level - 1} terlebih dahulu."
            ),
        )

    bank = exam_service.fetch_bank(db, data.id_level)
    try:
        exam = exam_service.create_session(data.id_pengguna, data.id_level, bank)
    except exam_service.ExamError as exc:
        _raise_exam_error(exc)

    return {
        "session_id": exam.session_id,
        "id_level": exam.id_level,
        "soal": exam.main_questions(),
        "progres": exam.progress(),
    }


@app.post("/api/ujian/{session_id}/jawab", tags=["Ujian"])
async def jawab_ujian(
    session_id: str,
    id_pengguna: int = Form(..., gt=0),
    id_kata: int = Form(..., gt=0),
    file: UploadFile = File(...),
):
    """Nilai rekaman memakai pipeline DNN-HMM + GOP/GOT yang sama. Benar/salah ditentukan backend."""
    exam = _session_or_404(session_id, id_pengguna)
    try:
        word = exam.check_can_answer(id_kata)
    except exam_service.ExamError as exc:
        _raise_exam_error(exc)

    result = await _score_upload(file, word["hanzi"], word["pinyin"])
    correct = result.get("status") == "correct"
    try:
        outcome = exam.record_answer(id_kata, correct)
    except exam_service.ExamError as exc:
        _raise_exam_error(exc)

    return {
        "status": "correct" if correct else "incorrect",
        "hasil_evaluasi": result,
        **outcome,
    }


@app.post("/api/ujian/{session_id}/bonus", tags=["Ujian"])
def ambil_bonus(session_id: str, data: UjianPenggunaRequest):
    exam = _session_or_404(session_id, data.id_pengguna)
    try:
        return exam.make_bonus_group()
    except exam_service.ExamError as exc:
        _raise_exam_error(exc)


@app.post("/api/ujian/{session_id}/selesai", tags=["Ujian"])
def selesai_ujian(session_id: str, data: UjianPenggunaRequest, db: DbSession):
    exam = _session_or_404(session_id, data.id_pengguna)
    try:
        ringkasan = exam.summary()
    except exam_service.ExamError as exc:
        _raise_exam_error(exc)

    if not exam.saved:
        # Format penyimpanan pada tabel riwayat_latihan yang sudah ada (tanpa kolom baru):
        #   jumlah_tepat = kredit kelulusan, jumlah_kurang_tepat = total soal - kredit, skor_akhir = kredit/total x 100
        riwayat = RiwayatLatihan(
            id_pengguna=exam.id_pengguna,
            id_level=exam.id_level,
            skor_akhir=Decimal(str(ringkasan["nilai_kelulusan"])),
            jumlah_tepat=ringkasan["kredit_kelulusan"],
            jumlah_kurang_tepat=ringkasan["total_soal"] - ringkasan["kredit_kelulusan"],
        )
        try:
            db.add(riwayat)
            db.commit()
            exam.saved = True
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception("Gagal menyimpan hasil ujian")
            raise HTTPException(
                status_code=500,
                detail="Hasil ujian belum tersimpan karena kesalahan database. Silakan coba lagi.",
            ) from exc

    level_id = exam.id_level
    if ringkasan["lulus"]:
        if level_id < max(exam_service.EXAM_TOTALS):
            pesan = f"Selamat! Kamu lulus Level {level_id}. Level {level_id + 1} sekarang terbuka."
            level_berikutnya = level_id + 1
        else:
            pesan = "Selamat! Kamu lulus Level 3. Semua level terbuka dan mode Latihan Bebas aktif."
            level_berikutnya = None
    else:
        target = f"Level {level_id + 1}" if level_id < max(exam_service.EXAM_TOTALS) else "mode Latihan Bebas"
        pesan = (
            f"Belum lulus. Capai nilai minimal {exam_service.PASSING_PERCENT}% pada Level {level_id} "
            f"terlebih dahulu; {target} tetap terkunci."
        )
        level_berikutnya = None

    return {**ringkasan, "tersimpan": exam.saved, "pesan": pesan, "level_berikutnya_terbuka": level_berikutnya}


# -------------------- LATIHAN BEBAS --------------------
@app.get("/api/latihan-bebas/kata", tags=["Latihan Bebas"])
def kata_latihan_bebas(
    db: DbSession,
    id_pengguna: int = Query(gt=0),
    id_level: int = Query(gt=0),
    jumlah: int = Query(ge=1, le=1000),
):
    _require_user(db, id_pengguna)
    if id_level not in exam_service.EXAM_TOTALS:
        raise HTTPException(status_code=404, detail="Level tidak ditemukan.")
    info = exam_service.level_status(db, id_pengguna)
    if not exam_service.all_levels_passed(info):
        raise HTTPException(
            status_code=403,
            detail="Latihan Bebas terbuka setelah Level 1, 2, dan 3 berhasil dibuka dengan nilai minimal 60%.",
        )
    bank = exam_service.fetch_bank(db, id_level)
    if jumlah > len(bank):
        raise HTTPException(
            status_code=422,
            detail=f"Jumlah kata melebihi data tersedia. Level {id_level} memiliki {len(bank)} kata.",
        )
    words = random.sample(list(bank.values()), jumlah)
    return {"id_level": id_level, "jumlah": jumlah, "soal": words}


# -------------------- PENERJEMAH OFFLINE (Mandarin -> Indonesia) --------------------
@app.post("/api/terjemah", tags=["Penerjemah"])
def terjemahkan_hanzi(data: TerjemahRequest):
    """Terjemahan offline lewat Argos Translate. Tidak disimpan ke database maupun file."""
    try:
        hasil = translator_service.translate_hanzi(data.hanzi)
    except translator_service.TranslatorUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Penerjemah offline gagal")
        raise HTTPException(status_code=502, detail="Arti belum tersedia saat ini. Silakan coba lagi.") from exc

    if not hasil["indonesia"]:
        raise HTTPException(status_code=502, detail="Arti belum tersedia untuk kata ini.")
    return {
        "hanzi": data.hanzi,
        "arti": hasil["indonesia"],
        "arti_inggris": hasil["inggris"],
        "sumber": "Argos Translate (offline, via bahasa Inggris)",
    }


# -------------------- ABOUT PAGE --------------------
@app.get("/about", tags=["Frontend"], include_in_schema=False)
def about():
    about_file = STATIC_DIR / "about.html"

    if not about_file.is_file():
        raise HTTPException(
            status_code=404,
            detail="Halaman About tidak ditemukan."
        )

    return FileResponse(about_file)


# UI assets use the same origin as the API, so local development does not require CORS.
app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static"
)
