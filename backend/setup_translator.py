"""Unduh model Argos Translate (zh->en dan en->id) satu kali. Jalankan dari folder backend:
    python -m app.setup_translator
"""
import argostranslate.package as package

package.update_package_index()
available = package.get_available_packages()
for src, dst in (("zh", "en"), ("en", "id")):
    pkg = next((p for p in available if p.from_code == src and p.to_code == dst), None)
    if pkg is None:
        print(f"[GAGAL] Paket {src}->{dst} tidak ditemukan di indeks Argos.")
        continue
    print(f"Mengunduh dan memasang {src}->{dst} ...")
    package.install_from_path(pkg.download())
print("Selesai. Model terjemahan offline siap dipakai.")
