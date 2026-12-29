-- ═══════════════════════════════════════════════════════════════════════════
--  Fortuna bot — asosiy baza (Google Sheets o'rniga)
--  Supabase -> SQL Editor'da BIR MARTA ishga tushiring. Qayta ishga tushirish
--  xavfsiz (if not exists / create or replace).
--  Ikkala bot (@gallaorol_fbbot, @fortunakredit_bot) bitta bazadan foydalanadi.
-- ═══════════════════════════════════════════════════════════════════════════

-- ── Bot foydalanuvchilari (eski "user" varag'i) ────────────────────────────
create table if not exists public.bot_users (
  id          bigint primary key,                 -- Telegram ID
  username    text,
  first_name  text,
  last_name   text,
  phone       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

-- Foydalanuvchi qaysi botdan foydalanadi va shu botni bloklaganmi.
-- (Bir odam ikkala botda bo'lishi mumkin — holati har bot uchun alohida.)
create table if not exists public.bot_user_bots (
  user_id     bigint not null references public.bot_users(id) on delete cascade,
  bot         text   not null,                    -- bot username, masalan gallaorol_fbbot
  status      text   not null default 'Faol' check (status in ('Faol', 'Bloklagan')),
  first_seen  timestamptz not null default now(),
  last_seen   timestamptz not null default now(),
  primary key (user_id, bot)
);
-- Chiqib ketgan (botni to'xtatgan) vaqti: kunlik "kim qo'shildi, kim chiqib ketdi" xabari uchun
alter table public.bot_user_bots add column if not exists left_at timestamptz;
create index if not exists bot_user_bots_bot_idx on public.bot_user_bots (bot, status);

-- ── Xodimlar / sub-adminlar (eski "sub_adminlar" varag'i) ──────────────────
create table if not exists public.staff (
  id          bigint primary key,                 -- Telegram ID
  username    text,
  first_name  text,
  last_name   text,
  phone       text,
  birthday    date,
  status      text not null default 'Faol',       -- Faol | Chiqib ketdi
  joined_at   timestamptz not null default now()
);

-- Kunlik reklama screenshot soni (eski sana ustunlari)
create table if not exists public.ad_counts (
  staff_id    bigint not null references public.staff(id) on delete cascade,
  day         date   not null,
  count       integer not null default 0,
  primary key (staff_id, day)
);
create index if not exists ad_counts_day_idx on public.ad_counts (day);

-- Har bir hisoblangan rasm: ikkala bot bir xabarni ikki marta sanamasligi
-- va bir rasm bir kunda qayta yuborilsa aniqlanishi uchun.
create table if not exists public.ad_events (
  chat_id     bigint not null,
  message_id  bigint not null,
  staff_id    bigint not null,
  day         date   not null,
  file_uid    text   not null,
  duplicate   boolean not null default false,
  created_at  timestamptz not null default now(),
  primary key (chat_id, message_id)
);
create index if not exists ad_events_file_idx on public.ad_events (staff_id, day, file_uid);

-- Sheets'dagi "Mart 2026" kabi oylik jamlangan ustunlar (tarix uchun)
create table if not exists public.ad_monthly_archive (
  staff_id    bigint not null references public.staff(id) on delete cascade,
  month       date   not null,                    -- oyning 1-sanasi
  total       integer not null default 0,
  primary key (staff_id, month)
);

-- Rasmni hisoblash: atomik. Natija:
--   -2 — bu xabar allaqachon hisoblangan (masalan, ikkinchi bot) -> jim
--   -1 — shu rasm bugun allaqachon yuborilgan (dublikat)
--   n  — bugungi yangi son
create or replace function public.ad_register(
  p_staff bigint, p_day date, p_chat bigint, p_msg bigint, p_file text
) returns integer
language plpgsql
security definer
set search_path = public
as $$
declare
  c integer;
begin
  insert into ad_events (chat_id, message_id, staff_id, day, file_uid)
  values (p_chat, p_msg, p_staff, p_day, p_file)
  on conflict (chat_id, message_id) do nothing;
  if not found then
    return -2;
  end if;

  if exists (select 1 from ad_events
             where staff_id = p_staff and day = p_day and file_uid = p_file
               and not (chat_id = p_chat and message_id = p_msg)) then
    update ad_events set duplicate = true where chat_id = p_chat and message_id = p_msg;
    return -1;
  end if;

  insert into ad_counts (staff_id, day, count) values (p_staff, p_day, 1)
  on conflict (staff_id, day) do update set count = ad_counts.count + 1
  returning count into c;
  return c;
end;
$$;

-- So'nggi N kun bo'yicha jami (statistika va reyting)
create or replace function public.ad_totals(p_from date, p_to date)
returns table (staff_id bigint, total bigint)
language sql stable
set search_path = public
as $$
  select staff_id, sum(count)::bigint
  from ad_counts
  where day between p_from and p_to
  group by staff_id;
$$;

-- ── Guruhlar (eski "guruhlar" varag'i) — har bot uchun alohida qator ──────
create table if not exists public.tg_groups (
  chat_id         bigint not null,
  bot             text   not null,
  title           text,
  chat_type       text,
  status          text   not null default 'Faol', -- Faol | Faol emas
  first_admin_at  timestamptz,
  checked_at      timestamptz not null default now(),
  link_mode       text   not null default 'jim_ochirish'
                  check (link_mode in ('ogohlantirib_ochirish', 'jim_ochirish', 'ruxsat')),
  note            text,
  primary key (chat_id, bot)
);

-- ── Filiallar (eski "malumotlar" varag'i) ─────────────────────────────────
-- Supabase -> Table Editor orqali Excel kabi tahrirlash mumkin.
create table if not exists public.branches (
  id               bigint generated by default as identity primary key,
  sort             integer not null default 0,
  region           text,          -- Viloyat
  district         text,          -- Tuman yoki shahar
  address          text,          -- Manzil
  name             text not null, -- Filial
  manager          text,          -- Filial boshqaruvchisi
  manager_phone    text,          -- Boshqaruvchi (shaxsiy) raqami
  office_phone     text,          -- Boshqaruvchi (filial) raqami
  reception        text,          -- Qabulxona
  credit_dept      text,          -- Kredit bo'limi
  collection_dept  text,          -- Unduruv bo'limi
  accounting       text,          -- Buxgalteriya
  map_url          text,          -- Lokatsiya (qisqa havola)
  map_url_full     text,          -- Location (to'liq havola)
  internal_number  text,          -- Ichki nomer
  responsible      text,          -- Biriktirilgan mas'ul xodim
  lat              double precision,
  lng              double precision,
  active           boolean not null default true
);

-- ── Majburiy obuna kanallari (eski channels.json) ─────────────────────────
create table if not exists public.sub_channels (
  channel     text primary key,   -- @kanal yoki -100...
  added_at    timestamptz not null default now()
);

-- ── Media ombori: rasm/videolar yopiq Telegram kanalda saqlanadi ──────────
-- Fayl Telegram serverida turadi; bazada faqat uning manzili (kanal + xabar).
-- file_id har bot uchun boshqacha, shuning uchun media_file_ids da keshlanadi.
create table if not exists public.media (
  id          bigint generated by default as identity primary key,
  key         text   not null,    -- guruh nomi: pensiya, ish_haqi, fortuna, vacancy ...
  kind        text   not null,    -- photo | video | animation | document
  chat_id     bigint not null,    -- ombor kanal ID si
  message_id  bigint not null,
  caption     text,
  active      boolean not null default true,
  created_at  timestamptz not null default now(),
  unique (chat_id, message_id)
);
create index if not exists media_key_idx on public.media (key) where active;

create table if not exists public.media_file_ids (
  media_id    bigint not null references public.media(id) on delete cascade,
  bot         text   not null,
  file_id     text   not null,
  primary key (media_id, bot)
);

-- ── Vakansiyalar (eski vakansiyalar.json) ─────────────────────────────────
create table if not exists public.vacancies (
  id          bigint generated by default as identity primary key,
  text        text   not null,
  media_id    bigint references public.media(id) on delete set null,
  created_at  timestamptz not null default now()
);

-- ── Turli kichik sozlamalar ───────────────────────────────────────────────
create table if not exists public.bot_kv (
  key         text primary key,
  value       jsonb,
  updated_at  timestamptz not null default now()
);

-- ── Kredit turlari (avval 9 ta alohida .py fayl edi) ──────────────────────
-- Bot ichida /admin -> "Kredit turlari" orqali tahrirlanadi, yangisi qo'shiladi.
-- "Kredit muddati/summasi" qatorlari raqamlardan avtomatik yasaladi.
create table if not exists public.products (
  key           text primary key,                 -- callback kaliti: pensiya
  sort          int not null default 100,
  emoji         text not null default '💳',
  title         text not null,                    -- tugmadagi nom
  heading       text,                             -- karta sarlavhasi
  audience      text,                             -- "Kredit turlari" ro'yxatidagi qator
  conditions    text,                             -- har qatorda bitta shart
  documents     text,                             -- har qatorda bitta hujjat
  rate          numeric(6,2),                     -- yillik %, bo'sh bo'lsa kalkulyator yo'q
  min_amount    bigint,
  max_amount    bigint,
  min_months    int,
  max_months    int,
  grace_days    int not null default 0,           -- 30 -> birinchi oy foizsiz
  car_year      boolean not null default false,   -- avto yilini so'rash
  new_car_rate  numeric(6,2),                     -- so'nggi 5 yillik avto uchun %
  media_key     text,                             -- media ombori kaliti (#pensiya)
  active        boolean not null default true,
  updated_at    timestamptz not null default now()
);

-- Foizlar ataylab bo'sh: repo ochiq. Ular bazada turadi, /tahrir orqali kiritiladi.
insert into public.products (key, sort, emoji, title, heading, audience, conditions, documents,
                             rate, min_amount, max_amount, min_months, max_months,
                             grace_days, car_year, new_car_rate, media_key) values
('pensiya', 10, '✅', 'Pensiya', 'Pensiya asosida kredit', 'Pensionerlar',
 E'Faqatgina qarilik pensiya olish huquqiga ega shaxslarga\nPensiya miqdori 750 000 soʻmdan kam boʻlmasligi kerak',
 E'Pasport\nPensiya plastik kartasi', null, 3000000, 30000000, 12, 24, 0, false, null, 'pensiya'),
('ish_haqi', 20, '💼', 'Ish haqi', 'Ish haqi asosida kredit', 'Rasmiy daromadga ega shaxslar',
 E'Rasmiy daromadga ega shaxslarga\nKafil asosida: 20 – 40 mln so''mgacha',
 E'Pasport\nIsh haqi plastik kartasi\n<i>(Harbiylar uchun ish joyidan ish haqi ma''lumotnomasi)</i>',
 null, 3000000, 40000000, 12, 36, 0, false, null, 'ish_haqi'),
('garov', 30, '🚗', 'Avtomashina garov', 'Avtomashina garov asosida kredit', 'Avtomashina egalari',
 E'2000-yildan yuqori mashinalar garovga olinadi\nSo''nggi 5 yilda ishlab chiqarilgan avtomashinalar uchun foiz stavkasidan chegirma mavjud\nGarov mashina egasining nomida bo''lishi shart (yoki ishonchnomada sotish va garovga qo''yish huquqi bo''lishi kerak)',
 E'Pasport (turmush o''rtog''ining garovga qo''yishga roziligi haqida ariza)\nTexpasport\nAvtomobil',
 null, 3000000, 300000000, 12, 36, 0, true, null, 'avto_garov'),
('biznes', 40, '🏢', 'Biznes uchun', 'Biznes uchun mikroqarz', 'Biznes egalari',
 E'Tadbirkorlik faoliyati bilan shug''ullanuvchilar uchun',
 E'Pasport\nPlastik karta yoki bank hisobraqami aylanmasidan ko''chirma\nSTIR (INN)\nIjara shartnomasi\nBiznes faoliyatini tasdiqlovchi hujjatlar\nKafil talab qilinadi',
 null, 10000000, 20000000, 12, 24, 0, false, null, 'biznes_uchun'),
('hamkor', 50, '🤝', 'Hamkor', 'Hamkor krediti', 'Budjet tashkiloti xodimlari (Hamkor)',
 E'Tashkilotimizdan birinchi marta kredit olayotgan budjet tashkilotlari xodimlari uchun',
 E'Pasport\nIsh haqi plastik kartasi', null, 3000000, 20000000, 12, 12, 30, false, null, 'hamkor'),
('avto_drive', 60, '🚘', 'Avto-Drive', 'Avto-Drive mikroqarzi', 'Avto-Drive (avtomobil egalariga)',
 E'Shaxsiy avtomobilga ega jismoniy shaxslarga',
 E'Shaxsni tasdiqlovchi hujjat (pasport, ID karta)\nTexpasport (qarz oluvchi nomida bo''lgan mashina)\nSug''urta polisi',
 null, 3000000, 10000000, 12, 12, 0, false, null, 'avto_drive'),
('taxi_bandlik', 70, '🚖', 'Taxi-Bandlik', 'Taxi-Bandlik mikroqarzi', 'Taxi-Bandlik (taksi haydovchilari)',
 E'Taksi faoliyati bilan shug''ullanuvchi shaxslarga',
 E'Shaxsni tasdiqlovchi hujjat (pasport, ID karta)\nTexpasport (qarz oluvchi nomida bo''lgan mashina)\nSug''urta polisi\nBandlik guvohnomasi\nTaksichilik faoliyati uchun berilgan litsenziya\nOnlayn taksi ilovalaridagi tushum va buyurtmalar (Yandex Taxi, Best Taxi va h.k.)',
 null, 3000000, 10000000, 12, 12, 0, false, null, 'taxi_bandlik'),
('oila', 80, '🏠', 'OILA mikroqarzi', 'Oila mikroqarzi', 'Chet elda ishlovchilar va ularning oilasi (OILA)',
 E'Chet elda ishlovchi jismoniy shaxs o''zi yoki yaqin qarindoshlariga (ota-ona yoki turmush o''rtog''i) ajratiladi',
 E'O''zi yoki yaqin qarindoshining chet elda ishlashini asoslovchi hujjatlar\nQarindoshlikni tasdiqlovchi hujjatlar (Nikoh guvohnomasi yoki my.gov.uz platformasidagi hujjatlar)\nKarta aylanmalari yoki xalqaro pul o''tkazmalari cheklari\nPatent (chet elda ishlovchi bo''lsa)\nBoshqa zarur hujjatlar kredit mutaxassisi tomonidan ma''lum qilinadi',
 null, 3000000, 10000000, 12, 12, 0, false, null, 'oila'),
('oson', 90, '💳', 'OSON mikroqarzi', 'OSON mikroqarzi', 'OSON (rasmiy daromadsiz, karta aylanmasi bo''yicha)',
 E'Rasmiy daromadga ega bo''lmagan jismoniy shaxslarga (karta aylanmasi bo''yicha)\n20 yoshdan yuqori, muomalaga layoqatli shaxslarga',
 E'Pasport\nBank plastik kartasi', null, 2000000, 5000000, 12, 12, 0, false, null, 'oson')
on conflict (key) do nothing;

-- ── Kalkulyator (/kredit): 1 marta tekin + har bir taklif uchun 3 marta (sub_adminga 5) ──
-- Taklif faqat YANGI foydalanuvchi havola orqali kirib, telefonini tasdiqlaganda hisoblanadi.
create table if not exists public.referrals (
  invited_id  bigint primary key,                  -- taklif qilingan (bir odam bir marta)
  inviter_id  bigint not null,                     -- taklif qilgan
  bot         text,
  confirmed   boolean not null default false,      -- telefon tasdiqlangach true
  reward      int,                                 -- null: calc_per_ref (3); sub_admin taklifi: calc_admin_ref (5)
  created_at  timestamptz not null default now()
);
alter table public.referrals add column if not exists reward int;
create index if not exists referrals_inviter_idx on public.referrals (inviter_id) where confirmed;

create table if not exists public.calc_quota (
  user_id     bigint primary key,
  used        int not null default 0,              -- necha marta ishlatgan
  bonus       int not null default 0,              -- bosh admin qo'lda qo'shgan imkoniyat
  updated_at  timestamptz not null default now()
);

-- p_consume=true: bitta imkoniyatni ishlatadi (qolmagan bo'lsa -1);
-- p_consume=false: faqat qolgan imkoniyatlar sonini qaytaradi.
-- Har 10 ta tasdiqlangan taklif uchun yana p_per_10 bonus. (core/referral.py quota_rows bilan bir xil hisob)
drop function if exists public.calc_quota_use(bigint, int, int, boolean);
create or replace function public.calc_quota_use(p_user bigint, p_free int, p_per_ref int, p_consume boolean, p_per_10 int default 5)
returns int language plpgsql security definer set search_path = public as $$
declare v_used int; v_bonus int; v_allowed int; v_refs int; v_count int;
begin
  insert into calc_quota (user_id) values (p_user) on conflict do nothing;
  select used, bonus into v_used, v_bonus from calc_quota where user_id = p_user for update;
  select coalesce(sum(coalesce(reward, p_per_ref)), 0), count(*) into v_refs, v_count
    from referrals where inviter_id = p_user and confirmed;
  v_allowed := p_free + v_bonus + v_refs + (v_count / 10) * p_per_10;
  if not p_consume then return greatest(v_allowed - v_used, 0); end if;
  if v_used >= v_allowed then return -1; end if;
  update calc_quota set used = used + 1, updated_at = now() where user_id = p_user;
  return v_allowed - v_used - 1;
end $$;

-- ── Xavfsizlik: RLS yoqiladi, policy berilmaydi ───────────────────────────
-- Natijada anon kalit hech narsani o'qiy/yoza olmaydi; faqat bot
-- (service_role / sb_secret kaliti) kiradi. Kelajakdagi web versiya ham
-- server tomonda shu kalit bilan ishlaydi.
alter table public.bot_users          enable row level security;
alter table public.bot_user_bots      enable row level security;
alter table public.staff              enable row level security;
alter table public.ad_counts          enable row level security;
alter table public.ad_events          enable row level security;
alter table public.ad_monthly_archive enable row level security;
alter table public.tg_groups          enable row level security;
alter table public.branches           enable row level security;
alter table public.sub_channels       enable row level security;
alter table public.media              enable row level security;
alter table public.media_file_ids     enable row level security;
alter table public.vacancies          enable row level security;
alter table public.bot_kv             enable row level security;
alter table public.products           enable row level security;
alter table public.referrals          enable row level security;
alter table public.calc_quota         enable row level security;

revoke execute on function public.ad_register(bigint, date, bigint, bigint, text) from public, anon, authenticated;
revoke execute on function public.ad_totals(date, date) from public, anon, authenticated;
grant execute on function public.ad_register(bigint, date, bigint, bigint, text) to service_role;
grant execute on function public.ad_totals(date, date) to service_role;
revoke execute on function public.calc_quota_use(bigint, int, int, boolean, int) from public, anon, authenticated;
grant execute on function public.calc_quota_use(bigint, int, int, boolean, int) to service_role;


-- ═══════════════════════════════════════════════════════════════════════════
--  KO'RISH UCHUN (Sheets o'rniga): "hisobot" sxemasidagi o'zbekcha jadvallar
--  Supabase -> Table Editor -> yuqori chapdagi "schema" ro'yxatidan "hisobot"
--  ni tanlang. Bular faqat ko'rish uchun (view) — ma'lumot asosiy jadvallardan
--  avtomatik olinadi, alohida yangilash shart emas. API orqali ochilmaydi.
-- ═══════════════════════════════════════════════════════════════════════════
create schema if not exists hisobot;
revoke all on schema hisobot from public, anon, authenticated;

create or replace view hisobot.foydalanuvchilar as
select row_number() over (order by u.created_at) as "T/r",
       u.id                                    as "Telegram ID",
       case when u.username is not null then '@' || u.username end as "Username",
       u.first_name                            as "Ism",
       u.last_name                             as "Familiya",
       u.phone                                 as "Telefon",
       to_char(u.created_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY HH24:MI') as "Qo'shilgan",
       to_char(u.updated_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY HH24:MI') as "Oxirgi faollik",
       (select string_agg(b.bot || ': ' || b.status, ', ' order by b.bot)
          from public.bot_user_bots b where b.user_id = u.id) as "Botlar / holati"
from public.bot_users u;

create or replace view hisobot.xodimlar as
select row_number() over (order by s.joined_at) as "T/r",
       s.id as "Telegram ID",
       case when s.username is not null then '@' || s.username end as "Username",
       s.first_name as "Ism", s.last_name as "Familiya", s.phone as "Telefon",
       to_char(s.birthday, 'DD.MM.YYYY') as "Tug'ilgan sana",
       s.status as "Holati",
       to_char(s.joined_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY') as "Qo'shilgan"
from public.staff s;

-- Sheets'dagidek: xodim × joriy oy kunlari (01..31) + jami
create or replace view hisobot.reklama_joriy_oy as
select trim(coalesce(s.first_name, '') || ' ' || coalesce(s.last_name, '')) as "Xodim",
       s.status as "Holati",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 1), 0) as "01",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 2), 0) as "02",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 3), 0) as "03",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 4), 0) as "04",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 5), 0) as "05",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 6), 0) as "06",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 7), 0) as "07",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 8), 0) as "08",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 9), 0) as "09",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 10), 0) as "10",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 11), 0) as "11",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 12), 0) as "12",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 13), 0) as "13",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 14), 0) as "14",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 15), 0) as "15",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 16), 0) as "16",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 17), 0) as "17",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 18), 0) as "18",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 19), 0) as "19",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 20), 0) as "20",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 21), 0) as "21",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 22), 0) as "22",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 23), 0) as "23",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 24), 0) as "24",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 25), 0) as "25",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 26), 0) as "26",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 27), 0) as "27",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 28), 0) as "28",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 29), 0) as "29",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 30), 0) as "30",
  coalesce(sum(c.count) filter (where extract(day from c.day) = 31), 0) as "31",
  coalesce(sum(c.count), 0) as "Jami"
from public.staff s
left join public.ad_counts c
  on c.staff_id = s.id
 and c.day >= date_trunc('month', (now() at time zone 'Asia/Tashkent'))::date
group by s.id, s.first_name, s.last_name, s.status
order by "Jami" desc;

-- Oylar kesimida jami (arxiv + joriy kunlik sonlar)
create or replace view hisobot.reklama_oylik as
with t as (
  select staff_id, date_trunc('month', day)::date as month, sum(count) as total
    from public.ad_counts group by 1, 2
  union all
  select staff_id, month, total from public.ad_monthly_archive
)
select trim(coalesce(s.first_name, '') || ' ' || coalesce(s.last_name, '')) as "Xodim",
       to_char(t.month, 'YYYY-MM') as "Oy",
       sum(t.total)                as "Jami"
from t join public.staff s on s.id = t.staff_id
group by 1, 2
order by 2 desc, 3 desc;

create or replace view hisobot.guruhlar as
select g.title as "Guruh", g.chat_id as "Chat ID", g.bot as "Bot", g.status as "Holati",
       g.link_mode as "Havola sozlamasi",
       to_char(g.first_admin_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY') as "Admin bo'lgan",
       to_char(g.checked_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY HH24:MI') as "Tekshirilgan"
from public.tg_groups g;

create or replace view hisobot.kredit_turlari as
select p.sort as "Tartib", p.emoji || ' ' || p.title as "Kredit turi", p.rate as "Foiz",
       p.min_amount as "Min summa", p.max_amount as "Max summa",
       p.min_months as "Min oy", p.max_months as "Max oy",
       case when p.active then 'Ha' else 'Yo''q' end as "Faol", p.key as "Kalit"
from public.products p;

create or replace view hisobot.statistika as
select (select count(*) from public.bot_users)                                     as "Jami foydalanuvchi",
       (select count(*) from public.bot_users where coalesce(phone, '') <> '')      as "Telefon bergan",
       (select count(*) from public.bot_users
         where created_at >= now() - interval '7 days')                             as "Oxirgi 7 kunda yangi",
       (select count(distinct user_id) from public.bot_user_bots where status = 'Faol') as "Faol",
       (select count(distinct user_id) from public.bot_user_bots where status = 'Bloklagan') as "Bloklagan",
       (select count(*) from public.staff where status <> 'Chiqib ketdi')           as "Faol xodim",
       (select count(*) from public.tg_groups where status = 'Faol')                as "Faol guruh";

-- ── Web panel: foydalanuvchilar ro'yxati (T/r, har bot bo'yicha holat, oxirgi faollik) ──
create or replace view public.panel_users with (security_invoker = true) as
select row_number() over (order by u.created_at, u.id) as tr,
       u.id, u.username, u.first_name, u.last_name, u.phone, u.created_at, u.updated_at,
       case when bool_and(b.status = 'Faol') then 'Faol'
            when bool_and(b.status = 'Bloklagan') then 'Bloklagan'
            when count(b.bot) = 0 then null
            else 'Qisman' end as status,
       string_agg('@' || b.bot || ': ' || b.status, ', ' order by b.bot) as bots,
       greatest(max(b.last_seen), u.updated_at) as last_seen
from public.bot_users u
left join public.bot_user_bots b on b.user_id = u.id
group by u.id;
revoke all on public.panel_users from anon, authenticated;
grant select on public.panel_users to service_role;

-- Panel "Kalkulyator limiti": barcha foydalanuvchilar, kim taklif qilgan, kimlarni taklif qilgan.
-- Jami limit va qoldiq core/referral.py quota_rows da hisoblanadi (sozlamalar o'sha yerda).
create or replace view public.panel_quota with (security_invoker = true) as
select i.user_id,
       nullif(trim(coalesce(u.first_name, '') || ' ' || coalesce(u.last_name, '')), '') as name,
       u.username, u.phone, u.status, u.bots, u.created_at,
       (s.id is not null) as is_staff,
       coalesce(q.used, 0) as used, coalesce(q.bonus, 0) as bonus, q.updated_at,
       r.inviter_id,
       nullif(trim(coalesce(iu.first_name, '') || ' ' || coalesce(iu.last_name, '')), '') as inviter_name,
       r.confirmed as inviter_confirmed,
       coalesce(x.inv_count, 0) as inv_count, coalesce(x.inv_wait, 0) as inv_wait,
       coalesce(x.ref_fixed, 0) as ref_fixed, coalesce(x.ref_null, 0) as ref_null,
       coalesce(x.invited, '[]'::jsonb) as invited,
       case when x.inviter_id is null then 'Yo''q' else 'Bor' end as inv_state
from (select id as user_id from public.bot_users union select user_id from public.calc_quota) i
left join public.panel_users u on u.id = i.user_id
left join public.staff s on s.id = i.user_id and s.status <> 'Chiqib ketdi'
left join public.calc_quota q on q.user_id = i.user_id
left join public.referrals r on r.invited_id = i.user_id
left join public.bot_users iu on iu.id = r.inviter_id
left join (
  select f.inviter_id,
         count(*) filter (where f.confirmed) as inv_count,
         count(*) filter (where not f.confirmed) as inv_wait,
         sum(f.reward) filter (where f.confirmed) as ref_fixed,
         count(*) filter (where f.confirmed and f.reward is null) as ref_null,
         jsonb_agg(jsonb_build_object('id', f.invited_id,
                     'name', nullif(trim(coalesce(b.first_name, '') || ' ' || coalesce(b.last_name, '')), ''),
                     'username', b.username, 'phone', b.phone, 'confirmed', f.confirmed, 'at', f.created_at)
                   order by f.created_at desc) as invited
  from public.referrals f left join public.bot_users b on b.id = f.invited_id
  group by f.inviter_id) x on x.inviter_id = i.user_id;
revoke all on public.panel_quota from public, anon, authenticated;
grant select on public.panel_quota to service_role;

-- ── Haftalik reklama tanlovi (handlers/tanlov.py). test = true — sinov rejimi yozuvlari ──
create table if not exists public.contest_rounds (
  id          bigint generated always as identity primary key,
  week        date not null,                      -- qabul tugaydigan juma
  test        boolean not null default false,
  status      text not null default 'qabul' check (status in ('qabul','baholash','natija','elon','yopiq')),
  submit_until timestamptz not null,
  announce_at  timestamptz not null,
  judge_until  timestamptz not null,
  overdue     boolean not null default false,
  remind_key  text,                               -- boshliqqa oxirgi eslatma vaqti
  nudge_key   text,                               -- ish yubormaganlarga oxirgi eslatma vaqti
  ads         jsonb,                              -- 2-yo'nalish g'oliblari
  ads_all     jsonb,                              -- natija kunidagi hamma xodim screenshotlari (panel uchun)
  prize_1     bigint check (prize_1 >= 0),
  prize_2     bigint check (prize_2 >= 0),
  boss_at     timestamptz,
  admin_at    timestamptz,
  created_at  timestamptz not null default now(),
  unique (week, test)
);
create table if not exists public.contest_entries (
  id         bigint generated always as identity primary key,
  round_id   bigint not null references public.contest_rounds(id) on delete cascade,
  staff_id   bigint not null references public.staff(id),
  kind       text not null check (kind in ('photo','video','animation','document')),
  file_id    text not null,
  file_uid   text not null,
  group_msg  bigint,
  group_chat bigint,
  score      smallint check (score between 1 and 10),
  scored_at  timestamptz,
  created_at timestamptz not null default now(),
  constraint contest_one_per_week unique (round_id, staff_id),
  constraint contest_file_once unique (file_uid)
);
create index if not exists contest_entries_staff on public.contest_entries(staff_id);
create table if not exists public.contest_extensions (
  round_id bigint not null references public.contest_rounds(id) on delete cascade,
  staff_id bigint not null references public.staff(id),
  until    timestamptz not null,
  primary key (round_id, staff_id)
);
create index if not exists contest_extensions_staff on public.contest_extensions(staff_id);
-- G'oliblik sertifikatlari: havolasi /certs/<id> (web/certs.py), rasmi shu yerda saqlanadi
create table if not exists public.contest_certs (
  id         uuid primary key,
  round_id   bigint not null references public.contest_rounds(id) on delete cascade,
  staff_id   bigint not null references public.staff(id),
  direction  smallint not null check (direction in (1, 2)),   -- 1 Creator, 2 Screenshot
  name       text not null,
  period     text not null,
  image      bytea not null,
  sent_at    timestamptz,
  created_at timestamptz not null default now(),
  constraint contest_cert_once unique (round_id, staff_id, direction)
);
create index if not exists contest_certs_staff on public.contest_certs(staff_id);

-- Qo'yilgan ball bazada ham o'zgarmaydi
create or replace function public.contest_score_lock() returns trigger
language plpgsql set search_path = '' as $$
begin
  if old.score is not null and new.score is distinct from old.score then
    raise exception 'Qo''yilgan ballni o''zgartirib bo''lmaydi';
  end if;
  return new;
end $$;
drop trigger if exists contest_score_lock on public.contest_entries;
create trigger contest_score_lock before update on public.contest_entries
  for each row execute function public.contest_score_lock();

alter table public.contest_rounds     enable row level security;
alter table public.contest_entries    enable row level security;
alter table public.contest_extensions enable row level security;
alter table public.contest_certs      enable row level security;
revoke all on public.contest_rounds, public.contest_entries, public.contest_extensions, public.contest_certs from anon, authenticated;
revoke execute on function public.contest_score_lock() from public, anon, authenticated;

create or replace view hisobot.tanlov as
select r.week as "Hafta (juma)", e.id as "Ish №",
       trim(coalesce(s.first_name, '') || ' ' || coalesce(s.last_name, '')) as "Xodim",
       e.kind as "Turi", e.score as "Ball",
       to_char(e.created_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY HH24:MI') as "Yuborilgan",
       to_char(e.scored_at at time zone 'Asia/Tashkent', 'DD.MM.YYYY HH24:MI') as "Baholangan"
from public.contest_entries e
join public.contest_rounds r on r.id = e.round_id
left join public.staff s on s.id = e.staff_id
where not r.test
order by r.week desc, e.score desc nulls last;

-- Zaxira nusxa uchun (core/backup.py): baza hajmi va barcha jadvallarning tuzilishi
create or replace function public.backup_info() returns jsonb
language sql stable security definer set search_path = '' as $$
  select jsonb_build_object('size', pg_catalog.pg_database_size(pg_catalog.current_database()), 'tables', (
    select jsonb_agg(jsonb_build_object(
      'name', c.relname,
      'cols', (select jsonb_agg(a.attname order by a.attnum) from pg_catalog.pg_attribute a
                where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped and a.attgenerated = ''),
      'pk', (select jsonb_agg(a.attname order by a.attnum) from pg_catalog.pg_index i
               join pg_catalog.pg_attribute a on a.attrelid = c.oid and a.attnum = any(i.indkey)
              where i.indrelid = c.oid and i.indisprimary),
      'serial', (select min(a.attname) from pg_catalog.pg_attribute a
                  where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
                    and pg_catalog.pg_get_serial_sequence('public.' || pg_catalog.quote_ident(c.relname), a.attname) is not null),
      'refs', (select coalesce(jsonb_agg(distinct r.relname), '[]'::jsonb) from pg_catalog.pg_constraint f
                 join pg_catalog.pg_class r on r.oid = f.confrelid
                where f.conrelid = c.oid and f.contype = 'f')) order by c.relname)
    from pg_catalog.pg_class c
   where c.relnamespace = 'public'::pg_catalog.regnamespace and c.relkind = 'r'))
$$;
revoke execute on function public.backup_info() from public, anon, authenticated;
grant execute on function public.backup_info() to service_role;

-- ── Qulflar: bitta token — bitta polling; umumiy ishlar — bitta servisda (2026-12, Upstash o'rniga) ──
create table if not exists public.bot_locks (
  key        text primary key,
  owner      text not null,
  expires_at timestamptz not null
);
alter table public.bot_locks enable row level security;

-- Bo'sh yoki muddati o'tgan bo'lsa olinadi, o'ziniki bo'lsa muddati uzayadi
create or replace function public.lock_take(p_key text, p_owner text, p_ttl int) returns boolean
language plpgsql security definer set search_path = '' as $$
declare v_owner text;
begin
  insert into public.bot_locks as l (key, owner, expires_at)
  values (p_key, p_owner, pg_catalog.now() + pg_catalog.make_interval(secs => p_ttl))
  on conflict (key) do update set owner = excluded.owner, expires_at = excluded.expires_at
    where l.owner = excluded.owner or l.expires_at < pg_catalog.now()
  returning l.owner into v_owner;
  return v_owner is not null;
end $$;

-- Faqat egasi bo'shata oladi
create or replace function public.lock_release(p_key text, p_owner text) returns boolean
language sql security definer set search_path = '' as $$
  with d as (delete from public.bot_locks where key = p_key and owner = p_owner returning 1)
  select exists (select 1 from d)
$$;

revoke execute on function public.lock_take(text, text, int) from public, anon, authenticated;
revoke execute on function public.lock_release(text, text) from public, anon, authenticated;
grant execute on function public.lock_take(text, text, int) to service_role;
grant execute on function public.lock_release(text, text) to service_role;

-- ── Kompyuter dasturlari nazorati (2026-12): qaysi dastur qaysi kompyuterda, ruxsat, promo kod ──
-- Yopiq kalit va parol kodi bot_kv da (apps_key, apps_admin). Repo ochiq: qiymati bu yerga yozilmasin.
create table if not exists public.apps (
  key          text primary key,
  title        text not null,
  trial_days   int  not null default 30,         -- yangi kompyuterga sinov
  offline_days int  not null default 7,          -- internetsiz ko'pi bilan
  servers      jsonb not null default '[]',      -- server manzili o'zgarsa, dasturlar yangisini shu yerdan biladi
  created_at   timestamptz not null default now()
);
create table if not exists public.app_devices (
  id           bigint generated always as identity primary key,
  app_key      text not null references public.apps(key),
  hw           text not null,                    -- kompyuter belgisi (SHA-256), seriya raqamlari saqlanmaydi
  pc           text not null default '',
  win_user     text not null default '',
  branch       text not null default '',
  user_id      bigint references public.bot_users(id) on delete set null,   -- kim ishlatadi (Telegram); bitta odamda bir necha kompyuter bo'ladi
  link_code    text unique,                      -- botga ulash uchun bir martalik havola
  link_until   timestamptz,
  ask          text not null default '',         -- promo so'rovi: wait — kutyapti, no — rad etilgan; auto — sinov o'zi ochilgan
  os           text not null default '',
  version      text not null default '',
  ip           text not null default '',
  first_seen   timestamptz not null default now(),
  last_seen    timestamptz not null default now(),
  expires_at   timestamptz,
  permanent    boolean not null default false,
  blocked      boolean not null default false,
  told         boolean not null default false,   -- "muddat tugadi" xabari yuborilganmi
  fails        int not null default 0,           -- ketma-ket xato parol
  locked_until timestamptz,
  unique (app_key, hw)
);
create table if not exists public.app_ips (
  device_id  bigint not null references public.app_devices(id) on delete cascade,
  ip         text not null,
  first_seen timestamptz not null default now(),
  last_seen  timestamptz not null default now(),
  primary key (device_id, ip)
);
create table if not exists public.app_promos (
  code       text primary key,
  app_key    text not null references public.apps(key),
  days       int,                                -- null: doimiy ruxsat
  device_id  bigint references public.app_devices(id) on delete cascade,   -- null: birinchi kiritgan kompyuter
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  off        boolean not null default false,     -- bosh admin faolsizlantirgan
  used_by    bigint references public.app_devices(id) on delete set null,
  used_at    timestamptz
);
create index if not exists app_devices_user_idx on public.app_devices (user_id);
create index if not exists app_promos_device_idx on public.app_promos (device_id);
create index if not exists app_promos_used_by_idx on public.app_promos (used_by);
create index if not exists app_promos_app_idx on public.app_promos (app_key);
alter table public.apps        enable row level security;
alter table public.app_devices enable row level security;
alter table public.app_ips     enable row level security;
alter table public.app_promos  enable row level security;
insert into public.apps (key, title) values ('scoring', 'Scoring') on conflict (key) do nothing;
