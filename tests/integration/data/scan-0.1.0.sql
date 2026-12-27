PRAGMA user_version = 2;
BEGIN TRANSACTION;
CREATE TABLE candidates (
        provider TEXT NOT NULL,
        asin TEXT NOT NULL,
        payload TEXT NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (provider, asin)
    ) WITHOUT ROWID;
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0000','{"asin":"B0TEST0000","title":"Nordwick Thermobecher NW-700 Edelstahl 450 ml Schwarz","gtins":["09520000000004"],"source":"amazon_search"}',1.80098082371371412e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0001','{"asin":"B0TEST0001","title":"Nordwick Thermobecher NW-701 Edelstahl 450 ml Schwarz","gtins":["09520000000011"],"source":"amazon_search"}',1.80098082391128873e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0002','{"asin":"B0TEST0002","title":"Nordwick Thermobecher NW-702 Edelstahl 450 ml Schwarz","gtins":["09520000000028"],"source":"amazon_search"}',1.80098082412589931e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0003','{"asin":"B0TEST0003","title":"Nordwick Thermobecher NW-703 Edelstahl 450 ml Schwarz","gtins":["09520000000035"],"source":"amazon_search"}',1.80098082435742449e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0004','{"asin":"B0TEST0004","title":"Nordwick Thermobecher NW-704 Edelstahl 450 ml Schwarz","gtins":["09520000000042"],"source":"amazon_search"}',1.8009808245704689e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0005','{"asin":"B0TEST0005","title":"Nordwick Thermobecher NW-705 Edelstahl 450 ml Schwarz","gtins":["09520000000059"],"source":"amazon_search"}',1.80098082477988147e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0006','{"asin":"B0TEST0006","title":"Nordwick Thermobecher NW-706 Edelstahl 450 ml Schwarz","gtins":["09520000000066"],"source":"amazon_search"}',1.80098082498504567e+09);
INSERT INTO "candidates" VALUES('amazon_search','B0TEST0007','{"asin":"B0TEST0007","title":"Nordwick Thermobecher NW-707 Edelstahl 450 ml Schwarz","gtins":["09520000000073"],"source":"amazon_search"}',1.80098082518518471e+09);
CREATE TABLE decisions (
        listing_id TEXT NOT NULL,
        asin TEXT NOT NULL,
        decision TEXT NOT NULL,
        amazon_title TEXT,
        fingerprint TEXT NOT NULL,
        decided_at REAL NOT NULL,
        PRIMARY KEY (listing_id, asin)
    ) WITHOUT ROWID;
CREATE TABLE exported_asins (
        asin TEXT PRIMARY KEY,
        first_exported_at REAL NOT NULL,
        last_exported_at REAL NOT NULL
    ) WITHOUT ROWID;
CREATE TABLE listings (
        id INTEGER PRIMARY KEY,
        scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
        listing_id TEXT NOT NULL,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        payload TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        done INTEGER NOT NULL DEFAULT 0,
        expires_at REAL,
        UNIQUE (scan_id, listing_id)
    );
INSERT INTO "listings" VALUES(1,1,'110000000000','Nordwick Thermobecher NW-700 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000000','{}','e58804d811e6910eb71a7a9e',1,NULL);
INSERT INTO "listings" VALUES(2,1,'110000000001','Nordwick Thermobecher NW-701 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000001','{}','2175a0a8d7f3d2d3c9571573',1,NULL);
INSERT INTO "listings" VALUES(3,1,'110000000002','Nordwick Thermobecher NW-702 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000002','{}','3a59bb17d11b3d181f7cd893',1,NULL);
INSERT INTO "listings" VALUES(4,1,'110000000003','Nordwick Thermobecher NW-703 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000003','{}','b6f483014bb1dad3993b9f52',1,NULL);
INSERT INTO "listings" VALUES(5,1,'110000000004','Nordwick Thermobecher NW-704 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000004','{}','70c379d3ef307b61f2e0333b',1,NULL);
INSERT INTO "listings" VALUES(6,1,'110000000005','Nordwick Thermobecher NW-705 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000005','{}','313098cab6190d2189a4a658',1,NULL);
INSERT INTO "listings" VALUES(7,1,'110000000006','Nordwick Thermobecher NW-706 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000006','{}','3d1dc79ad20f120d2d053d4c',1,NULL);
INSERT INTO "listings" VALUES(8,1,'110000000007','Nordwick Thermobecher NW-707 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000007','{}','265e55ce502c21085511bb33',1,NULL);
INSERT INTO "listings" VALUES(9,1,'110000000008','Nordwick Thermobecher NW-708 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000008','{"listing_id":"110000000008","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-708 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000008","image_urls":["https://i.ebayimg.com/images/g/Pic8/s-l1600.webp"],"price":19.99,"currency":"EUR"}','9ec1cf49872faa109c66c7e5',0,NULL);
INSERT INTO "listings" VALUES(10,1,'110000000009','Nordwick Thermobecher NW-709 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000009','{"listing_id":"110000000009","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-709 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000009","image_urls":["https://i.ebayimg.com/images/g/Pic9/s-l1600.webp"],"price":19.99,"currency":"EUR"}','187941f149d209526f862abc',0,NULL);
INSERT INTO "listings" VALUES(11,1,'110000000010','Nordwick Thermobecher NW-710 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000010','{"listing_id":"110000000010","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-710 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000010","image_urls":["https://i.ebayimg.com/images/g/Pic10/s-l1600.webp"],"price":19.99,"currency":"EUR"}','ec34eb3d4f82e7615eea8514',0,NULL);
INSERT INTO "listings" VALUES(12,1,'110000000011','Nordwick Thermobecher NW-711 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000011','{"listing_id":"110000000011","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-711 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000011","image_urls":["https://i.ebayimg.com/images/g/Pic11/s-l1600.webp"],"price":19.99,"currency":"EUR"}','35d17803af97761aaa1af3f6',0,NULL);
INSERT INTO "listings" VALUES(13,1,'110000000012','Nordwick Thermobecher NW-712 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000012','{"listing_id":"110000000012","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-712 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000012","image_urls":["https://i.ebayimg.com/images/g/Pic12/s-l1600.webp"],"price":19.99,"currency":"EUR"}','33fbc99e877df06a42694128',0,NULL);
INSERT INTO "listings" VALUES(14,1,'110000000013','Nordwick Thermobecher NW-713 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000013','{"listing_id":"110000000013","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-713 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000013","image_urls":["https://i.ebayimg.com/images/g/Pic13/s-l1600.webp"],"price":19.99,"currency":"EUR"}','89895840f87c5d95d547d107',0,NULL);
INSERT INTO "listings" VALUES(15,1,'110000000014','Nordwick Thermobecher NW-714 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000014','{"listing_id":"110000000014","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-714 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000014","image_urls":["https://i.ebayimg.com/images/g/Pic14/s-l1600.webp"],"price":19.99,"currency":"EUR"}','de756f12808f60440384852c',0,NULL);
INSERT INTO "listings" VALUES(16,1,'110000000015','Nordwick Thermobecher NW-715 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000015','{"listing_id":"110000000015","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-715 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000015","image_urls":["https://i.ebayimg.com/images/g/Pic15/s-l1600.webp"],"price":19.99,"currency":"EUR"}','41181e0078e1ccfdf6ef90ab',0,NULL);
INSERT INTO "listings" VALUES(17,1,'110000000016','Nordwick Thermobecher NW-716 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000016','{"listing_id":"110000000016","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-716 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000016","image_urls":["https://i.ebayimg.com/images/g/Pic16/s-l1600.webp"],"price":19.99,"currency":"EUR"}','197bd12e12f2886d9c3c34c5',0,NULL);
INSERT INTO "listings" VALUES(18,1,'110000000017','Nordwick Thermobecher NW-717 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000017','{"listing_id":"110000000017","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-717 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000017","image_urls":["https://i.ebayimg.com/images/g/Pic17/s-l1600.webp"],"price":19.99,"currency":"EUR"}','a6a7c4d0b0328e699c04fbf6',0,NULL);
INSERT INTO "listings" VALUES(19,1,'110000000018','Nordwick Thermobecher NW-718 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000018','{"listing_id":"110000000018","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-718 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000018","image_urls":["https://i.ebayimg.com/images/g/Pic18/s-l1600.webp"],"price":19.99,"currency":"EUR"}','a6e6b254c801d3a116db4786',0,NULL);
INSERT INTO "listings" VALUES(20,1,'110000000019','Nordwick Thermobecher NW-719 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000019','{"listing_id":"110000000019","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-719 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000019","image_urls":["https://i.ebayimg.com/images/g/Pic19/s-l1600.webp"],"price":19.99,"currency":"EUR"}','8ca9350ba16b01cd99c0b4dd',0,NULL);
INSERT INTO "listings" VALUES(21,1,'110000000020','Nordwick Thermobecher NW-720 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000020','{"listing_id":"110000000020","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-720 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000020","image_urls":["https://i.ebayimg.com/images/g/Pic20/s-l1600.webp"],"price":19.99,"currency":"EUR"}','0b1288c6753d75986f4717f6',0,NULL);
INSERT INTO "listings" VALUES(22,1,'110000000021','Nordwick Thermobecher NW-721 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000021','{"listing_id":"110000000021","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-721 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000021","image_urls":["https://i.ebayimg.com/images/g/Pic21/s-l1600.webp"],"price":19.99,"currency":"EUR"}','a0047bf41707bb21f7380cb2',0,NULL);
INSERT INTO "listings" VALUES(23,1,'110000000022','Nordwick Thermobecher NW-722 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000022','{"listing_id":"110000000022","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-722 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000022","image_urls":["https://i.ebayimg.com/images/g/Pic22/s-l1600.webp"],"price":19.99,"currency":"EUR"}','0f5ff450fac8d78e0c0ee09a',0,NULL);
INSERT INTO "listings" VALUES(24,1,'110000000023','Nordwick Thermobecher NW-723 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000023','{"listing_id":"110000000023","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-723 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000023","image_urls":["https://i.ebayimg.com/images/g/Pic23/s-l1600.webp"],"price":19.99,"currency":"EUR"}','3cad89ddffafc29d1761f0fb',0,NULL);
INSERT INTO "listings" VALUES(25,1,'110000000024','Nordwick Thermobecher NW-724 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000024','{"listing_id":"110000000024","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-724 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000024","image_urls":["https://i.ebayimg.com/images/g/Pic24/s-l1600.webp"],"price":19.99,"currency":"EUR"}','ee788ef823f886d2b0ef0ac9',0,NULL);
INSERT INTO "listings" VALUES(26,1,'110000000025','Nordwick Thermobecher NW-725 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000025','{"listing_id":"110000000025","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-725 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000025","image_urls":["https://i.ebayimg.com/images/g/Pic25/s-l1600.webp"],"price":19.99,"currency":"EUR"}','d7e5a1e16f32ea9c92aa9dcf',0,NULL);
INSERT INTO "listings" VALUES(27,1,'110000000026','Nordwick Thermobecher NW-726 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000026','{"listing_id":"110000000026","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-726 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000026","image_urls":["https://i.ebayimg.com/images/g/Pic26/s-l1600.webp"],"price":19.99,"currency":"EUR"}','08cb19d946cdd6250be8609a',0,NULL);
INSERT INTO "listings" VALUES(28,1,'110000000027','Nordwick Thermobecher NW-727 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000027','{"listing_id":"110000000027","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-727 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000027","image_urls":["https://i.ebayimg.com/images/g/Pic27/s-l1600.webp"],"price":19.99,"currency":"EUR"}','ec36b235d015b3e702962c1a',0,NULL);
INSERT INTO "listings" VALUES(29,1,'110000000028','Nordwick Thermobecher NW-728 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000028','{"listing_id":"110000000028","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-728 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000028","image_urls":["https://i.ebayimg.com/images/g/Pic28/s-l1600.webp"],"price":19.99,"currency":"EUR"}','33942545c864a30b2c0c30df',0,NULL);
INSERT INTO "listings" VALUES(30,1,'110000000029','Nordwick Thermobecher NW-729 Edelstahl 450 ml Schwarz','https://www.ebay.de/itm/110000000029','{"listing_id":"110000000029","seller":"nordwick_shop","title":"Nordwick Thermobecher NW-729 Edelstahl 450 ml Schwarz","url":"https://www.ebay.de/itm/110000000029","image_urls":["https://i.ebayimg.com/images/g/Pic29/s-l1600.webp"],"price":19.99,"currency":"EUR"}','329c05bf957692e9332099b4',0,NULL);
CREATE TABLE lookups (
        provider TEXT NOT NULL,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        asins TEXT NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (provider, kind, key)
    ) WITHOUT ROWID;
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000004','["B0TEST0000"]',1.80098082371371412e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000011','["B0TEST0001"]',1.80098082391128873e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000028','["B0TEST0002"]',1.80098082412589931e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000035','["B0TEST0003"]',1.80098082435742449e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000042','["B0TEST0004"]',1.8009808245704689e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000059','["B0TEST0005"]',1.80098082477988147e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000066','["B0TEST0006"]',1.80098082498504567e+09);
INSERT INTO "lookups" VALUES('amazon_search','code','09520000000073','["B0TEST0007"]',1.80098082518518471e+09);
CREATE TABLE matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_row INTEGER NOT NULL UNIQUE REFERENCES listings(id) ON DELETE CASCADE,
        scan_id INTEGER NOT NULL,
        listing_id TEXT NOT NULL,
        status TEXT NOT NULL,
        confidence REAL NOT NULL,
        asin TEXT,
        amazon_title TEXT,
        result TEXT NOT NULL,
        error TEXT,
        searched INTEGER NOT NULL,
        decision TEXT NOT NULL,
        link_asin TEXT,
        matcher_version TEXT NOT NULL,
        matched_at REAL NOT NULL
    );
INSERT INTO "matches" VALUES(1,1,1,'110000000000','exact',100.0,'B0TEST0000','Nordwick Thermobecher NW-700 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0000","title":"Nordwick Thermobecher NW-700 Edelstahl 450 ml Schwarz","gtins":["09520000000004"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000004"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW700"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0000','1+cascade+amazon_search+google_lens',1.79838882375059962e+09);
INSERT INTO "matches" VALUES(2,2,1,'110000000001','exact',100.0,'B0TEST0001','Nordwick Thermobecher NW-701 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0001","title":"Nordwick Thermobecher NW-701 Edelstahl 450 ml Schwarz","gtins":["09520000000011"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000011"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW701"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0001','1+cascade+amazon_search+google_lens',1.79838882405294036e+09);
INSERT INTO "matches" VALUES(3,3,1,'110000000002','exact',100.0,'B0TEST0002','Nordwick Thermobecher NW-702 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0002","title":"Nordwick Thermobecher NW-702 Edelstahl 450 ml Schwarz","gtins":["09520000000028"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000028"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW702"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0002','1+cascade+amazon_search+google_lens',1.79838882435656356e+09);
INSERT INTO "matches" VALUES(4,4,1,'110000000003','exact',100.0,'B0TEST0003','Nordwick Thermobecher NW-703 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0003","title":"Nordwick Thermobecher NW-703 Edelstahl 450 ml Schwarz","gtins":["09520000000035"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000035"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW703"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0003','1+cascade+amazon_search+google_lens',1.79838882466288375e+09);
INSERT INTO "matches" VALUES(5,5,1,'110000000004','exact',100.0,'B0TEST0004','Nordwick Thermobecher NW-704 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0004","title":"Nordwick Thermobecher NW-704 Edelstahl 450 ml Schwarz","gtins":["09520000000042"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000042"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW704"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0004','1+cascade+amazon_search+google_lens',1.79838882466288375e+09);
INSERT INTO "matches" VALUES(6,6,1,'110000000005','exact',100.0,'B0TEST0005','Nordwick Thermobecher NW-705 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0005","title":"Nordwick Thermobecher NW-705 Edelstahl 450 ml Schwarz","gtins":["09520000000059"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000059"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW705"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0005','1+cascade+amazon_search+google_lens',1.79838882496417498e+09);
INSERT INTO "matches" VALUES(7,7,1,'110000000006','exact',100.0,'B0TEST0006','Nordwick Thermobecher NW-706 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0006","title":"Nordwick Thermobecher NW-706 Edelstahl 450 ml Schwarz","gtins":["09520000000066"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000066"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW706"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0006','1+cascade+amazon_search+google_lens',1.79838882526559948e+09);
INSERT INTO "matches" VALUES(8,8,1,'110000000007','exact',100.0,'B0TEST0007','Nordwick Thermobecher NW-707 Edelstahl 450 ml Schwarz','{"candidate":{"asin":"B0TEST0007","title":"Nordwick Thermobecher NW-707 Edelstahl 450 ml Schwarz","gtins":["09520000000073"],"source":"amazon_search"},"alternatives":[],"evidence":[["GTIN",0.7,"support","Amazon finds it under the EAN/GTIN 9520000000073"],["Brand",1.0,"support","nordwick appears in both titles"],["Model number",1.0,"support","Same model number NW707"],["Volume",1.0,"support","Both 450 ml"],["Colour",1.0,"support","Both black"],["Material",1.0,"support","Both stainless"],["Title",1.0,"support","100% similar, 100% of the shorter title is found in the other"],["Pictures",null,"neutral","No picture could be compared"]]}',NULL,1,'none','B0TEST0007','1+cascade+amazon_search+google_lens',1.79838882526559948e+09);
CREATE TABLE partitions (
        scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        status TEXT NOT NULL,
        expected INTEGER,
        retrieved INTEGER NOT NULL,
        cursor TEXT,
        parent TEXT,
        detail TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (scan_id, key)
    );
INSERT INTO "partitions" VALUES(1,'all','split',11000,0,NULL,NULL,'eBay shows only 10,000 results per search');
INSERT INTO "partitions" VALUES(1,'price:0.00-4.99','complete',6,6,'3','all','');
INSERT INTO "partitions" VALUES(1,'price:5.00-9.99','complete',6,6,'3','all','');
INSERT INTO "partitions" VALUES(1,'price:10.00-14.99','complete',6,6,'3','all','');
INSERT INTO "partitions" VALUES(1,'price:15.00-19.99','complete',6,6,'3','all','');
INSERT INTO "partitions" VALUES(1,'price:20.00-29.99','complete',6,6,'3','all','');
INSERT INTO "partitions" VALUES(1,'price:30.00-49.99','pending',NULL,0,NULL,'all','');
INSERT INTO "partitions" VALUES(1,'price:50.00-79.99','pending',NULL,0,NULL,'all','');
INSERT INTO "partitions" VALUES(1,'price:80.00-149.99','pending',NULL,0,NULL,'all','');
INSERT INTO "partitions" VALUES(1,'price:150.00-399.99','pending',NULL,0,NULL,'all','');
INSERT INTO "partitions" VALUES(1,'price:400.00-','pending',NULL,0,NULL,'all','');
CREATE TABLE provider_usage (
        day TEXT NOT NULL,
        provider TEXT NOT NULL,
        scan_id INTEGER NOT NULL,
        requests INTEGER NOT NULL,
        tokens INTEGER NOT NULL,
        PRIMARY KEY (day, provider, scan_id)
    ) WITHOUT ROWID;
INSERT INTO "provider_usage" VALUES('2026-12-27','amazon_search',1,8,0);
INSERT INTO "provider_usage" VALUES('2026-12-27','ebay',1,21,0);
CREATE TABLE scans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        demo INTEGER NOT NULL,
        mode TEXT NOT NULL,
        input_text TEXT NOT NULL,
        seller_ref TEXT,
        label TEXT NOT NULL,
        state TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        issue TEXT,
        discovery_done INTEGER NOT NULL DEFAULT 0,
        coverage_complete INTEGER,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    , queue_id INTEGER);
INSERT INTO "scans" VALUES(1,'ebay',0,'cascade','https://www.ebay.de/usr/nordwick_shop','nordwick_shop','https://www.ebay.de/usr/nordwick_shop','running','',NULL,0,NULL,1.798388822244107e+09,1.79838882224644732e+09,1);
CREATE INDEX listings_pending ON listings (scan_id, id) WHERE done = 0;
CREATE INDEX listings_expiry ON listings (expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX matches_scan ON matches (scan_id, id);
CREATE INDEX matches_status ON matches (scan_id, status, decision, searched, id);
CREATE INDEX matches_link ON matches (scan_id, link_asin) WHERE link_asin IS NOT NULL;
CREATE INDEX matches_listing ON matches (listing_id);
CREATE INDEX candidates_expiry ON candidates (expires_at);
CREATE INDEX lookups_expiry ON lookups (expires_at);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('scans',1);
INSERT INTO "sqlite_sequence" VALUES('matches',8);
COMMIT;
