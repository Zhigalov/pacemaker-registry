-- Verified organizers by protocol identifier. All distances of the same start share the organizer.
CREATE TEMP TABLE event_organizer_backfill (
    source_event_id TEXT PRIMARY KEY,
    organizer TEXT NOT NULL
) ON COMMIT DROP;

INSERT INTO event_organizer_backfill (source_event_id, organizer) VALUES
    ('490b438c-8b18-4162-8382-4f1b480960cd', 'ООО «Комрадс»'), -- https://events.run-rus.com/event/Kogalymskiypolumarafon2026
    ('68fa5e38-6643-4fd3-9ca3-45a07cff746a', 'ООО «Комрадс»'), -- https://events.run-rus.com/event/SiriusAutodrom2026
    ('43c3227c-dac3-45f9-bb28-3031c2ba6070', 'ООО «Комрадс»'), -- https://events.run-rus.com/event/SochiMarafon2026
    ('2c792f6f-0bbe-4952-86b2-a16597e6e5f9', 'ООО «Комрадс»'), -- https://events.run-rus.com/event/Gorod233
    ('bfe98691-d20d-4f0c-aa68-e58f8a34cdbb', 'ООО «Комрадс»'), -- https://events.run-rus.com/event/Krasnobel
    ('21ca4584-8f8b-47df-85ee-4fbcef005074', 'Timerman'), -- https://events.run-rus.com/event/kazanmarathon2026
    ('52e5e2ab-fe50-40d1-8f7a-ff7ee8da1b15', 'Timerman'), -- https://events.run-rus.com/event/Ethnorun_Tatarstan_2026
    ('63b4313b-7660-4b21-a93c-8e8e1b0195ff', 'Timerman'), -- https://events.run-rus.com/event/Kazan_Night_Race_2026
    ('a39dc343-531d-4f3d-a7bf-059685e8869a', 'Timerman'), -- https://events.run-rus.com/event/AlmetyevskHalfMarathon2026
    ('712b955e-be6c-4d53-91ff-e2b1bde49835', 'Timerman'), -- https://events.run-rus.com/event/KazanNationalHalfMarathon2026
    ('93272fcf-da30-4900-9f15-8efb04d4f8e5', 'Timerman'), -- https://events.run-rus.com/event/ZRF_2026_Medeleevsk
    ('48fe2972-07dd-41c4-a6ac-9ddfdb404b39', 'Мир бега'), -- https://probeg.org/organizer/36/
    ('e9a3120b-eec5-4d37-812f-1ec222225034', 'Мир бега'), -- https://events.run-rus.com/event/BZK_Moscow_26
    ('cdb2dd93-5b44-4674-85a2-55381c1d4ab4', 'Мир бега'), -- https://events.run-rus.com/event/BZK_Rostov_26
    ('6410ee41-e0e6-441c-945e-1ff29afe012d', 'Мир бега'), -- https://events.run-rus.com/event/zabeg_vmeste
    ('6f9c699b-aabe-4770-8514-3f7c9b94782a', 'VOLGAMAN'), -- https://events.run-rus.com/event/SAMARSKIYKOSMIChESKIYPOLUMARAFONGSAMARA2026
    ('68230333-6c57-446d-8be0-c21df2781463', 'VOLGAMAN'), -- https://events.run-rus.com/event/NIGHTRACESAMARALIGHTS2026Samara
    ('721ad922-35a9-4038-8657-67d784b4eceb', 'VOLGAMAN'), -- https://events.run-rus.com/event/SamarskiyMezhdunarodnyyMarafonnakubokGlavygorodaSamarySamara2026
    ('fa5e692e-d2da-46d0-9390-342ad7232661', 'VOLGAMAN'), -- https://events.run-rus.com/event/ZabegPatriotovVbegemyedinygMoskva
    ('runc:moscow_marathon_10_km2026', 'Беговое сообщество'), -- https://moscowmarathon.runc.run/
    ('runc:moscow_marathon_42,2km_2026', 'Беговое сообщество'), -- https://moscowmarathon.runc.run/
    ('runc:spb_half_marathon_ss_2026', 'Беговое сообщество'), -- https://probeg.org/series/3866/
    ('runc:spb_marathon_wn_2026', 'Беговое сообщество'), -- https://wnmarathon.runc.run/
    ('1f8b50d5-fb37-4f51-a0fb-f0871205e38a', 'Уральские городские забеги'), -- https://events.run-rus.com/event/GorodskoyZimniyPolumarafonEvropaAziya2023
    ('2d94aec0-5167-45c9-9901-4017603a2f64', 'Уральские городские забеги'), -- https://racelist.ru/event/gorodskoy-zimniy-polumarafon-evropa-aziya-2026-5ae8f8ab11e5
    ('6d2aed1c-bc85-49d2-ab51-9bb57c00ceec', 'Уральские городские забеги'), -- https://ea-m.org/greynight2026
    ('15a93ac8-1e17-47d3-9d83-9a0e69fd9c67', 'Уральские городские забеги'), -- https://toplist.run/race/zabeg-maiskaya-groza-2026
    ('7e9110d8-9470-49ec-b6bf-b9171fec7b19', 'Фонд развития культуры и искусства Узбекистана'), -- https://www.acdf.uz/en/news/samarkand-marathon-international-race-series
    ('c92ed75d-7a42-4c77-8e11-6687c2ae4bd3', 'АНО «Рейтинг Спорт»'), -- https://events.run-rus.com/event/BlagotvoritelnyypolumarafonBEGIGEROY2026
    ('62a1f015-343d-436d-81ee-8eb54242f795', 'Фонд «Линия жизни»'), -- https://events.run-rus.com/event/ZabegRZH_26
    ('1d233776-db3b-461e-83e6-fca139e5b6a7', 'АНО «Спортивный город»'), -- https://www.tobolsk-city.ru/sobytiynyy-kalendar/tobolskiy-marafon/index.php
    ('71587e25-653f-4615-96a3-d9bf84f8b7c7', 'Ассоциация «Петербургский спорт»'), -- https://events.run-rus.com/event/ArenaMarafon2026
    ('be7a26fb-f07a-462e-abf2-5af533584794', 'Спортивная школа «Спартак» (Пермь)'), -- https://events.run-rus.com/event/Permskiymarafon2026
    ('6fb8e234-50aa-4896-9473-5827695152e7', 'АНО «Влюбляем в спорт»'), -- https://reg.russiarunning.com/event/Chelyabinskiymarafon2026
    ('cd58bf52-b5c9-47fa-8c9c-df1788c5b066', 'АНО «Уфимский марафон»'), -- https://events.run-rus.com/event/ufa2026
    ('aa8e3fd9-3e93-4340-aa6f-025092d21775', 'ООО «Космический марафон»'), -- https://events.run-rus.com/event/spacecarnival2026
    ('96e25620-763b-43e2-8036-36754ec8e4b0', 'Федерация лёгкой атлетики Тверской области'), -- https://probeg.org/dj_media/uploads/2026/260802_Pp_Tverskoy_polumarafon_Tver_171.pdf
    ('23c1f631-f226-4028-b2a7-8bbb00dc43de', 'МАУ «Тюменский городской многопрофильный центр»'), -- https://marathon72.ru/documentation/polozhenie.pdf
    ('dfb8ffa7-c4ff-4708-9e5b-3c8d31b8e280', 'ООО «ФПС Групп»'), -- https://reg.russiarunning.com/event/TyumenskiypolumarafonZaBegRF2026
    ('92b5a850-5848-46d2-93d7-b34a5851fbbb', '#Курганбежит'); -- https://disk.yandex.ru/i/HfsEp-7Sn2Yfvw

INSERT INTO organizers (name, normalized_name)
SELECT DISTINCT b.organizer, replace(lower(b.organizer), 'ё', 'е')
FROM event_organizer_backfill b
JOIN events e USING (source_event_id)
WHERE e.organizer_id IS NULL
ON CONFLICT (normalized_name) DO NOTHING;

UPDATE events e
SET organizer_id = o.id
FROM event_organizer_backfill b
JOIN organizers o ON o.normalized_name = replace(lower(b.organizer), 'ё', 'е')
WHERE e.source_event_id = b.source_event_id AND e.organizer_id IS NULL;
