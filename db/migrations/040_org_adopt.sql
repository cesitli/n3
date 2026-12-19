-- =============================================================================
-- 040 — Aktör türü ve tüzel kişilik, 2. aşama: işletmeyi kuruma taşıma.
--
-- Bugüne kadar işletme kişinin bir rolüydü ("Kuaför" rolü, o rolün sayfası ve işleri); verisi kişiye aitti.
-- Sahip, o rolü kendi kurduğu kuruma (039) bir kez taşır: rol, rolün işleri ve sayfaları, sayfaya bağlı
-- her kayıt (randevu, sipariş, yorum, ekip, izin, stok, gelir-gider defteri, iş emri, paket) ve rolün
-- hafızası kuruma geçer. Kimlikler değişmez, yalnız sahip (owner_id) değişir; sayfa adresi, müşterilerin
-- randevuları, teklif ve oda bağlantıları aynen çalışır. 016 ekip üyeleri aynı izinlerle çalışmaya devam eder.
--
-- Kişisel rolde işletme sayfası (randevu sayfası) varsa yalnız o sayfa ve ona bağlı kayıtlar taşınır; kişinin
-- kendi talepleri, ilanları ve hafızası kişide kalır.
--
-- Kurallar:
--   * Yalnız kişi kendi adına ve yalnız kurumun SAHİBİ olarak taşır. Kurum etkin (onaylı) olmalı.
--   * Hassas rol taşınmaz. Kurumda aynı adda rol varsa taşınmaz (karışmasın).
--   * Para kaydı (kredi defteri, 003 siparişi) olan işler şimdilik taşınmaz.
--   * Taşıma tek seferliktir ve geri alınmaz (kurumdan kişiye dönüş yok); iki tarafa da olay yazılır.
--   * Tedarikçiler ve müşteri notları: kişinin başka sayfası kalmıyorsa hepsi, kalıyorsa yalnız taşınan
--     sayfalara bağlı olanlar geçer.
--   * llm_calls kişide kalır (yalnız maliyet kaydı); ürün teklifleri (015) ve öğrenme sayaçları kişide kalır.
--
-- Eklenebilir-tablolar (olay, defter, stok hareketi, iş emri olayı, paket kullanımı) yalnız SAHİP alanı
-- değişecek biçimde ve yalnız bu fonksiyon içinde güncellenebilir (n3.owner_move bayrağı, n3_admin).
--
-- Çalıştırma (depo klasöründen, 039'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/040_org_adopt.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Bileşik yabancı anahtarlar ertelenebilir olsun (008'deki gibi; 008'den sonra eklenenler için).
DO $$
DECLARE c record;
BEGIN
  FOR c IN SELECT con.conname, rel.relname
             FROM pg_constraint con
             JOIN pg_class rel ON rel.oid = con.conrelid
             JOIN pg_namespace ns ON ns.oid = rel.relnamespace
            WHERE ns.nspname = 'core' AND con.contype = 'f'
              AND array_length(con.conkey, 1) > 1 AND NOT con.condeferrable LOOP
    EXECUTE format('ALTER TABLE core.%I ALTER CONSTRAINT %I DEFERRABLE INITIALLY IMMEDIATE', c.relname, c.conname);
  END LOOP;
END $$;

-- Eklenebilir tablolar: tek istisna, taşıma sırasında yalnız sahip alanının değişmesi.
CREATE OR REPLACE FUNCTION core.forbid_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF current_user = 'n3_admin' AND current_setting('n3.owner_move', true) = 'on'
     AND (to_jsonb(NEW) - 'owner_id') = (to_jsonb(OLD) - 'owner_id') THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION '% tablosu yalnizca eklenebilir', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END $$;

-- Taşıma (p_apply=false: yalnız ön izleme, hiçbir şey yazmaz). Dönüş: sayılar ve (varsa) engel.
CREATE OR REPLACE FUNCTION core.org_adopt(p_role text, p_org uuid, p_apply boolean DEFAULT false) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_edge   uuid;
  v_rnode  uuid;
  v_label  text;
  v_ref    text;
  v_int    uuid[];
  v_lst    uuid[];
  v_wo     uuid[];
  v_pk     uuid[];
  v_cust   uuid[];
  v_tok    uuid[];
  v_rest   boolean;
  v_personal boolean;
  v_oedge  uuid;
  v_out    jsonb;
BEGIN
  IF v_me IS NULL OR core.current_actor() IS NOT NULL
     OR NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = v_me AND owner_id = v_me AND kind = 'person') THEN
    RAISE EXCEPTION 'tasima kisi kendi adina yapilir' USING ERRCODE = '42501';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_org AND owner_id = p_org AND kind = 'org' AND status = 'active')
     OR (core.org_membership(p_org, v_me)).role IS DISTINCT FROM 'sahip' THEN
    RAISE EXCEPTION 'yalniz kurumun sahibi tasiyabilir' USING ERRCODE = '42501';
  END IF;
  SELECT e.id, r.id, r.attributes ->> 'label' INTO v_edge, v_rnode, v_label
    FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
   WHERE e.owner_id = v_me AND e.source_id = v_me AND e.role = 'holds_role' AND e.status IN ('active', 'proposed')
     AND r.kind = 'role' AND r.name = p_role
     AND (r.owner_id = v_me OR (p_role = 'personal' AND r.owner_id IS NULL))
     AND NOT coalesce((r.attributes ->> 'sensitive')::boolean, false);
  IF v_edge IS NULL THEN
    RAISE EXCEPTION 'rol bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_personal := p_role = 'personal';
  IF NOT v_personal AND EXISTS (SELECT 1 FROM core.nodes WHERE owner_id = p_org AND kind = 'role' AND name = p_role) THEN
    RAISE EXCEPTION 'kurumda bu adda rol var' USING ERRCODE = '23505';
  END IF;

  v_ref := left(encode(sha256(convert_to('n3-role:' || v_edge::text, 'UTF8')), 'hex'), 16);
  IF v_personal THEN
    -- Kişisel rolde yalnız işletme sayfası (randevu sayfası işi) ve onun yayındaki kaydı taşınır; kişinin
    -- kendi talepleri, ilanları ve hafızası kişide kalır. İşler kurumun kişisel rolüne bağlanır.
    SELECT coalesce(array_agg(id), '{}') INTO v_int FROM core.intents
     WHERE owner_id = v_me AND role_edge_id = v_edge AND kind = 'offer_booking';
    SELECT coalesce(array_agg(id), '{}') INTO v_lst FROM core.nodes
     WHERE owner_id = v_me AND kind = 'listing'
       AND id::text IN (SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = ANY (v_int));
    SELECT e.id INTO v_oedge FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
     WHERE e.owner_id = p_org AND e.source_id = p_org AND e.role = 'holds_role' AND e.status = 'active'
       AND r.kind = 'role' AND r.name = 'personal' AND r.owner_id IS NULL LIMIT 1;
  ELSE
    SELECT coalesce(array_agg(id), '{}') INTO v_int FROM core.intents WHERE owner_id = v_me AND role_edge_id = v_edge;
    SELECT coalesce(array_agg(id), '{}') INTO v_lst FROM core.nodes
     WHERE owner_id = v_me AND kind = 'listing'
       AND (attributes ->> 'role_ref' = v_ref
            OR id::text IN (SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = ANY (v_int)));
  END IF;
  SELECT coalesce(array_agg(id), '{}') INTO v_wo FROM core.work_orders WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  SELECT coalesce(array_agg(id), '{}') INTO v_pk FROM core.packages WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  SELECT coalesce(array_agg(DISTINCT c), '{}') INTO v_cust FROM (
    SELECT customer_id AS c FROM core.bookings WHERE owner_id = v_me AND listing_id = ANY (v_lst)
    UNION SELECT customer_id FROM core.shop_orders WHERE owner_id = v_me AND listing_id = ANY (v_lst)) x;
  SELECT coalesce(array_agg(id), '{}') INTO v_tok FROM core.auth_tokens
   WHERE owner_id = v_me AND intent_id = ANY (v_int) AND token_type <> 'session';
  -- Kişinin başka sayfası kalıyor mu? (tedarikçi ve müşteri notlarının hepsi mi, yalnız bağlıları mı)
  v_rest := EXISTS (SELECT 1 FROM core.nodes WHERE owner_id = v_me AND kind = 'listing' AND NOT id = ANY (v_lst));

  v_out := jsonb_build_object(
    'role', p_role, 'label', coalesce(v_label, p_role),
    'intents', cardinality(v_int), 'listings', cardinality(v_lst),
    'bookings', (SELECT count(*) FROM core.bookings WHERE owner_id = v_me AND listing_id = ANY (v_lst)),
    'orders', (SELECT count(*) FROM core.shop_orders WHERE owner_id = v_me AND listing_id = ANY (v_lst)),
    'cashbook', (SELECT count(*) FROM core.cashbook_entries WHERE owner_id = v_me AND listing_id = ANY (v_lst)),
    'stock', (SELECT count(*) FROM core.stock_items WHERE owner_id = v_me AND listing_id = ANY (v_lst)),
    'workorders', cardinality(v_wo), 'packages', cardinality(v_pk),
    'members', (SELECT count(*) FROM core.members WHERE owner_id = v_me AND listing_id = ANY (v_lst) AND status <> 'revoked'),
    'memories', CASE WHEN v_personal THEN 0
                     ELSE (SELECT count(*) FROM core.memories WHERE owner_id = v_me AND role_edge_id = v_edge) END);
  IF EXISTS (SELECT 1 FROM core.credit_ledger WHERE owner_id = v_me AND intent_id = ANY (v_int))
     OR EXISTS (SELECT 1 FROM core.orders WHERE owner_id = v_me AND intent_id = ANY (v_int)) THEN
    v_out := v_out || jsonb_build_object('blocked', 'money');
  ELSIF cardinality(v_int) = 0 AND cardinality(v_lst) = 0 THEN
    v_out := v_out || jsonb_build_object('blocked', 'empty');
  ELSIF v_rest AND EXISTS (SELECT 1 FROM core.stock_items a JOIN core.stock_items b
                             ON b.supplier_id = a.supplier_id AND b.owner_id = v_me AND NOT b.listing_id = ANY (v_lst)
                            WHERE a.owner_id = v_me AND a.listing_id = ANY (v_lst) AND a.supplier_id IS NOT NULL) THEN
    v_out := v_out || jsonb_build_object('blocked', 'shared_supplier');
  END IF;
  IF NOT p_apply OR v_out ? 'blocked' THEN
    RETURN v_out;
  END IF;

  -- Uygula: kimlikler aynı, sahip değişir. Tutarlılık sonda denetlenir; hata olursa hiçbir şey taşınmaz.
  PERFORM set_config('n3.owner_move', 'on', true);
  SET CONSTRAINTS ALL DEFERRED;

  IF v_personal THEN
    UPDATE core.intents SET role_edge_id = v_oedge WHERE id = ANY (v_int);
    UPDATE core.nodes SET owner_id = p_org WHERE owner_id = v_me AND id = ANY (v_lst);
  ELSE
    UPDATE core.edges SET owner_id = p_org, source_id = p_org, status = 'active' WHERE id = v_edge;   -- taşımak rolü kabul etmektir
    UPDATE core.nodes SET owner_id = p_org WHERE owner_id = v_me AND (id = v_rnode OR id = ANY (v_lst));
    UPDATE core.memories SET owner_id = p_org WHERE owner_id = v_me AND role_edge_id = v_edge;
  END IF;
  -- Teklif istenen kişilerin kaydı: yalnız taşınan işlerin bağlantılarında geçenler (kişinin kalan işlerinde
  -- de geçen kayıt kişide kalır).
  UPDATE core.nodes n SET owner_id = p_org
   WHERE n.owner_id = v_me AND n.kind = 'provider_contact'
     AND n.id::text IN (SELECT meta ->> 'provider_node_id' FROM core.auth_tokens WHERE id = ANY (v_tok))
     AND NOT EXISTS (SELECT 1 FROM core.auth_tokens t
                      WHERE t.owner_id = v_me AND NOT t.id = ANY (v_tok) AND t.meta ->> 'provider_node_id' = n.id::text);
  UPDATE core.intents SET owner_id = p_org WHERE id = ANY (v_int);
  UPDATE core.events SET owner_id = p_org WHERE owner_id = v_me AND intent_id = ANY (v_int);
  UPDATE core.jobs SET owner_id = p_org WHERE owner_id = v_me AND intent_id = ANY (v_int);
  UPDATE core.auth_tokens SET owner_id = p_org WHERE id = ANY (v_tok);

  UPDATE core.bookings SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.shop_orders SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.reviews SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.members SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.staff_leaves SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.suppliers s SET owner_id = p_org
   WHERE s.owner_id = v_me
     AND (NOT v_rest OR s.id IN (SELECT supplier_id FROM core.stock_items WHERE owner_id = v_me AND listing_id = ANY (v_lst)));
  UPDATE core.stock_items SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.stock_moves SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.cashbook_entries SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.cash_outcomes SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.work_orders SET owner_id = p_org WHERE id = ANY (v_wo);
  UPDATE core.work_order_events SET owner_id = p_org WHERE owner_id = v_me AND order_id = ANY (v_wo);
  UPDATE core.package_plans SET owner_id = p_org WHERE owner_id = v_me AND listing_id = ANY (v_lst);
  UPDATE core.packages SET owner_id = p_org WHERE id = ANY (v_pk);
  UPDATE core.package_uses SET owner_id = p_org WHERE owner_id = v_me AND package_id = ANY (v_pk);
  UPDATE core.customer_notes SET owner_id = p_org
   WHERE owner_id = v_me AND (NOT v_rest OR customer_id = ANY (v_cust));
  UPDATE core.reports SET target_owner = p_org WHERE target_owner = v_me AND target_id = ANY (v_lst);

  SET CONSTRAINTS ALL IMMEDIATE;   -- tutarsızlık varsa burada hata verir, hiçbir şey taşınmaz
  PERFORM set_config('n3.owner_move', '', true);

  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_org, 'user', v_me, 'app', 'inbound', 'org_adopted', v_out),
         (v_me, 'user', v_me, 'app', 'inbound', 'org_adopted', v_out || jsonb_build_object('org', p_org));
  RETURN v_out || jsonb_build_object('moved', true);
END $$;

REVOKE ALL ON FUNCTION core.org_adopt(text, uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.org_adopt(text, uuid, boolean) TO n3_app;

COMMIT;
