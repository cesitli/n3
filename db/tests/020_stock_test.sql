-- 020 stok testi: bos (deneme) veritabaninda, 012 ve 020 kurulduktan sonra: psql -f db/tests/020_stock_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Yeniden calistirilabilir.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
DELETE FROM core.stock_moves WHERE listing_id = '00000000-0000-0000-0000-0000000000f8';
DELETE FROM core.stock_items WHERE listing_id = '00000000-0000-0000-0000-0000000000f8';
DELETE FROM core.shop_orders WHERE listing_id = '00000000-0000-0000-0000-0000000000f8';
DELETE FROM core.suppliers WHERE owner_id = '00000000-0000-0000-0000-00000000000a';
DELETE FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f8';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000c','00000000-0000-0000-0000-00000000000c','person','Musteri','private','active','user'),
 ('00000000-0000-0000-0000-00000000000d','00000000-0000-0000-0000-00000000000d','person','Yabanci','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000f8','00000000-0000-0000-0000-00000000000a','listing','Bal Evi','public','active','user',
  '{"order":{"items":[{"name":"Bal · 1 kg","price_try":450,"stock":10},{"name":"Reçel","price_try":120}],"delivery":[{"kind":"pickup"}]}}');
INSERT INTO core.shop_orders (owner_id, listing_id, customer_id, items, delivery, total_try, hold_until, contact) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f8','00000000-0000-0000-0000-00000000000c',
  '[{"name":"Bal · 1 kg","qty":3},{"name":"Reçel","qty":2}]','{"kind":"pickup"}',1590, now()+interval '1 day','{"name":"M","phone":"5"}');
SELECT id AS sip FROM core.shop_orders WHERE listing_id = '00000000-0000-0000-0000-0000000000f8' \gset
RESET ROLE;

SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.decide_order(:'sip'::uuid, true) AS onay;
SELECT item, kind, delta, stock_after FROM core.stock_moves ORDER BY created_at;   -- bal −3 → 7; reçel stoksuz, yazilmaz
SELECT core.cancel_order(:'sip'::uuid) AS iptal;
SELECT kind, delta, stock_after FROM core.stock_moves WHERE kind = 'order_cancel';  -- +3 → 10
INSERT INTO core.suppliers (owner_id, name, phone_e164) VALUES ('00000000-0000-0000-0000-00000000000a','Arıcı Mehmet','+905551112233') RETURNING id AS tid \gset
SELECT * FROM core.stock_move('00000000-0000-0000-0000-0000000000f8','Bal · 1 kg','restock',20, :'tid'::uuid, 300);   -- 30
SELECT * FROM core.stock_move('00000000-0000-0000-0000-0000000000f8','Bal · 1 kg','waste',2);                          -- 28
SELECT * FROM core.stock_move('00000000-0000-0000-0000-0000000000f8','Bal · 1 kg','count',25);                         -- 25, −3
DO $$ BEGIN PERFORM core.stock_move('00000000-0000-0000-0000-0000000000f8','Bal · 1 kg','waste',99); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN exclusion_violation THEN RAISE NOTICE 'ok: eksiye dusmez'; END $$;
DO $$ BEGIN PERFORM core.stock_move('00000000-0000-0000-0000-0000000000f8','Reçel','restock',5); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: stoksuzda once sayim'; END $$;
DO $$ BEGIN PERFORM core.stock_move('00000000-0000-0000-0000-0000000000f8','Yok','count',5); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: olmayan kalem'; END $$;
DO $$ BEGIN PERFORM core.stock_move('00000000-0000-0000-0000-0000000000f8','Bal · 1 kg','restock',0); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: sifir gelis olmaz'; END $$;
SELECT (core.stock_move('00000000-0000-0000-0000-0000000000f8','Reçel','count',8)).stock AS recel_takipte;
DO $$ BEGIN UPDATE core.stock_moves SET delta = 0; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: hareket degistirilemez'; END $$;
INSERT INTO core.stock_items (owner_id, listing_id, item, min_stock, supplier_id) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f8','Bal · 1 kg', 30, :'tid'::uuid);
COMMIT;
-- sayfa formundan elle degisiklik: fark yazilir
RESET ROLE;
SELECT attributes #> '{order,items}' AS eski FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f8' \gset
UPDATE core.nodes SET attributes = jsonb_set(attributes, '{order,items,0,stock}', '40') WHERE id = '00000000-0000-0000-0000-0000000000f8';
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.stock_note_edit('00000000-0000-0000-0000-0000000000f8', :'eski'::jsonb) AS elle_yazilan;
SELECT item, kind, delta, stock_after FROM core.stock_moves WHERE kind = 'edit';    -- bal +15 → 40
COMMIT;
-- yabanci: goremez, hareket yazamaz
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
SELECT count(*) AS yabanci_gorur FROM core.stock_moves;
SELECT count(*) AS yabanci_tedarikci FROM core.suppliers;
DO $$ BEGIN PERFORM core.stock_move('00000000-0000-0000-0000-0000000000f8','Bal · 1 kg','count',1); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: yabanci stok degistiremez'; END $$;
COMMIT;
RESET ROLE;
SELECT count(*) AS hareket FROM core.stock_moves WHERE listing_id = '00000000-0000-0000-0000-0000000000f8';   -- 7
