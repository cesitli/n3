-- 021: Satista ana yol ilan (ozet -> ilani yayinla -> ilgilenenler -> teklifler); tanidiklara teklif
-- baglantisi gondermek istege bagli. Yalniz yol metinleri degisir (sell_asset, create_listing); sema degismez.
-- Tekrar calistirilabilir.
SET search_path = core, extensions, pg_catalog;

DO $$
DECLARE k text;
BEGIN
  FOREACH k IN ARRAY ARRAY['sell_asset', 'create_listing'] LOOP
    IF EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'journey' AND name = k) THEN
      PERFORM core.catalog_put('journey', k,
        (SELECT attributes FROM core.nodes WHERE owner_id IS NULL AND kind = 'journey' AND name = k)
        || jsonb_build_object(
             'confirm_label', 'Bu bilgilerle ilanını hazırlayalım mı?',
             'consequence', 'Onaylarsan ilanının nasıl görüneceğini gösteririm; yayınlamak senin onayınla olur. '
                            || 'İstersen tanıdıklarına da teklif bağlantısı gönderebilirsin.',
             'pick_title', 'Tanıdıklarına da sormak ister misin?'));
    END IF;
  END LOOP;
END $$;
