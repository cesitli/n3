# N3 (cesitliilanlar.com)

Sohbet-öncelikli, dinamik, LLM destekli platform. Başlangıç: PostgreSQL 18 + pgvector.

- docs/N3-Anayasa-v1.md      : ilkeler, güvenlik, para, KVKK
- docs/N3-Sozlesmeler-v1.md  : kart (UI) sözleşmesi, araç kayıt defteri
- db/migrations/001_core.sql : çekirdek şema (süper kullanıcıyla çalıştırın)
- db/tests/002_smoke_test.sql: duman testi (ROLLBACK, veri bırakmaz)

Çalıştırma:
    createdb n3_v2
    psql -d n3_v2 -f db/migrations/001_core.sql
    psql -d n3_v2 -f db/tests/002_smoke_test.sql

Durum: şema PG16'da yedek uuidv7 ve vektörsüz kopyayla test edildi (8/8 geçti); PG18+pgvector ile henüz denenmedi.
