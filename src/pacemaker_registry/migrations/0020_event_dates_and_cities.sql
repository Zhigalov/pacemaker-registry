ALTER TABLE events
    ADD COLUMN held_on DATE,
    ADD COLUMN city TEXT CHECK (city IS NULL OR btrim(city) <> '');

-- Dates and locations verified against protocols and organizers' schedules (#4).
UPDATE events AS event
SET held_on = metadata.held_on,
    city = metadata.city
FROM (VALUES
    ('490b438c-8b18-4162-8382-4f1b480960cd', DATE '2026-09-06', 'Когалым'),
    ('68fa5e38-6643-4fd3-9ca3-45a07cff746a', DATE '2026-04-05', 'Сириус'),
    ('21ca4584-8f8b-47df-85ee-4fbcef005074', DATE '2026-05-02', 'Казань'),
    ('runc:moscow_marathon_10_km2026', DATE '2026-09-26', 'Москва'),
    ('runc:moscow_marathon_42,2km_2026', DATE '2026-09-27', 'Москва'),
    ('48fe2972-07dd-41c4-a6ac-9ddfdb404b39', DATE '2026-09-13', 'Ярославль'),
    ('62a1f015-343d-436d-81ee-8eb54242f795', DATE '2026-08-29', 'Москва'),
    ('e9a3120b-eec5-4d37-812f-1ec222225034', DATE '2026-10-04', 'Москва'),
    ('cdb2dd93-5b44-4674-85a2-55381c1d4ab4', DATE '2026-08-23', 'Ростов Великий'),
    ('c92ed75d-7a42-4c77-8e11-6687c2ae4bd3', DATE '2026-05-24', 'Нижний Новгород'),
    ('1d233776-db3b-461e-83e6-fca139e5b6a7', DATE '2026-08-23', 'Тобольск'),
    ('dfb8ffa7-c4ff-4708-9e5b-3c8d31b8e280', DATE '2026-05-23', 'Тюмень'),
    ('23c1f631-f226-4028-b2a7-8bbb00dc43de', DATE '2026-06-14', 'Тюмень'),
    ('runc:spb_marathon_wn_2026', DATE '2026-07-04', 'Санкт-Петербург'),
    ('6f9c699b-aabe-4770-8514-3f7c9b94782a', DATE '2026-04-19', 'Самара'),
    ('43c3227c-dac3-45f9-bb28-3031c2ba6070', DATE '2026-11-01', 'Сочи'),
    ('68230333-6c57-446d-8be0-c21df2781463', DATE '2026-08-15', 'Самара'),
    ('721ad922-35a9-4038-8657-67d784b4eceb', DATE '2026-08-22', 'Самара'),
    ('93272fcf-da30-4900-9f15-8efb04d4f8e5', DATE '2026-05-23', 'Менделеевск'),
    ('52e5e2ab-fe50-40d1-8f7a-ff7ee8da1b15', DATE '2026-06-06', 'Казань'),
    ('63b4313b-7660-4b21-a93c-8e8e1b0195ff', DATE '2026-07-12', 'Казань'),
    ('a39dc343-531d-4f3d-a7bf-059685e8869a', DATE '2026-09-12', 'Альметьевск'),
    ('712b955e-be6c-4d53-91ff-e2b1bde49835', DATE '2026-10-11', 'Казань'),
    ('2c792f6f-0bbe-4952-86b2-a16597e6e5f9', DATE '2026-10-18', 'Краснодар'),
    ('71587e25-653f-4615-96a3-d9bf84f8b7c7', DATE '2026-10-24', 'Санкт-Петербург'),
    ('7e9110d8-9470-49ec-b6bf-b9171fec7b19', DATE '2026-11-08', 'Самарканд'),
    ('bfe98691-d20d-4f0c-aa68-e58f8a34cdbb', DATE '2026-10-10', 'Москва'),
    ('6410ee41-e0e6-441c-945e-1ff29afe012d', DATE '2026-11-08', 'Москва'),
    ('96e25620-763b-43e2-8036-36754ec8e4b0', DATE '2026-08-02', 'Тверь'),
    ('be7a26fb-f07a-462e-abf2-5af533584794', DATE '2026-09-06', 'Пермь'),
    ('6fb8e234-50aa-4896-9473-5827695152e7', DATE '2026-08-23', 'Челябинск'),
    ('cd58bf52-b5c9-47fa-8c9c-df1788c5b066', DATE '2026-09-13', 'Уфа'),
    ('92b5a850-5848-46d2-93d7-b34a5851fbbb', DATE '2026-05-17', 'Курган'),
    ('fa5e692e-d2da-46d0-9390-342ad7232661', DATE '2026-11-15', 'Москва'),
    ('runc:spb_half_marathon_ss_2026', DATE '2026-08-09', 'Санкт-Петербург'),
    ('6d2aed1c-bc85-49d2-ab51-9bb57c00ceec', DATE '2026-06-20', 'Екатеринбург'),
    ('15a93ac8-1e17-47d3-9d83-9a0e69fd9c67', DATE '2026-04-26', 'Екатеринбург'),
    ('1f8b50d5-fb37-4f51-a0fb-f0871205e38a', DATE '2025-12-14', 'Екатеринбург')
) AS metadata(source_event_id, held_on, city)
WHERE event.source_event_id = metadata.source_event_id;
