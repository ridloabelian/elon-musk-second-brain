---
title: Physics of Cost
category: framework
tags: [engineering, cost, scaling, first-principles]
aliases: [Unit Economics First Principles]
---

# Physics of Cost

Biaya sebenarnya sebuah produk atau sistem dibatasi oleh hukum fisika dan bahan dasar, bukan harga pasar atau vendor.

## Turunkan ke Batas Fisik

- **Hardware / Manufaktur:** Harga bahan mentah di pasar komoditas (baja, baterai, aluminium, silikon). Bandingkan pakai [[Idiot-Index]].
- **Software / SaaS / AI:** Compute (FLOPS/token), memori, storage, bandwidth, dan distribusi.
- **Organisasi:** Jam deep engineering yang benar-benar mengubah produk vs overhead rapat, birokrasi, dan layer manajemen.

## Cara Membunuh Biaya Inefisiensi

1. Audit komponen dengan [[Idiot-Index]] tertinggi dalam sistem.
2. Jalankan [[The-Algorithm]] secara berurutan: pertanyakan requirement, hapus step/vendor perantara, baru sederhanakan.
3. Bangun komponen inti in-house jika vendor mengambil margin berlebihan atau memperlambat cycle time.
4. Uji apakah unit economics masih sehat pada skala 10x hingga 100x menuju [[Rp-1-Triliun]].

## Pertanyaan Audit Biaya

- Jika kita hanya membayar listrik, bandwidth, compute, dan bahan baku dasar, berapa biaya minimum per unit?
- Vendor atau SaaS mana yang sebenarnya bisa diganti dengan 50 baris script internal tanpa bloat?

## Related

- [[Idiot-Index]]
- [[First-Principles]]
- [[The-Algorithm]]
- [[Rp-1-Triliun]]
