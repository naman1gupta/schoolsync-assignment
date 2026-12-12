# Data recon: the term 1 seed, plus a look at term 2

Run on 2026-12-12 against the local `schoolsync` database (PostgreSQL 16.16). Term 1 is loaded: 371,415 rows in
`raw_records`, nothing else. Term 2 was **not** loaded. I copied `seed/term_2/green_valley.sql.gz` into a session-only
`TEMP` table instead (query T0), so `raw_records` and the term 1 public tests are untouched.

Conventions in every query: "trimmed" means `btrim(x, E' \t\n\r\f\v')`, the trim set from CLAUDE.md decision 2.
"Row order" means `source_file COLLATE "C", source_row, id`. Every number below was produced by the query named next
to it (appendix).

## 1. Trap numbers: expected vs found

| Trap (suggestion) | Expected | Found | Query |
| --- | --- | --- | --- |
| GV students, Roll_No as integer: leading_zeros | failed = 2001 | **2001**: every Roll_No is 6 digits (000001 to 002000) | Q6 |
| GV students, ID = Roll_No: id_unique | failed = 1, sample `gv_students_2026.xlsx` row 418 | **1**, row **418** | Q6 |
| GV students, fixed ID = Roll_No + Section | passes | **0** repeats | Q6 |
| GV attendance, Date DD/MM/YYYY: type_cast | 125 of 250,000, passes | **125 / 250,000** = 0.0005 (passes, limit 0.001) | Q4 |
| GV attendance build | 250,000 / 249,875 / 125; 125 × (Date, cannot_convert) | 125 bad dates, 0 ID repeats, so **249,875** load | Q4, Q5, Q5c |
| GV exam_marks, Marks as integer: type_cast | 160 of 20,000 (0.008), fails | **160 / 20,000**, all `"AB"` | Q7 |
| GV exam_marks ID | Roll_No + Subject + Exam | Roll_No alone: **18,000** repeats; all three: **0** | Q7 |
| Sunrise exam_marks, Exam_Date: date_ambiguous | fails | **8,640 of 8,640** ambiguous (max day 11) | Q4 |
| Sunrise exam_marks, Score: not_empty | failed = 95 | **95** (`""`, key present) | Q8 |
| Sunrise classes, Std as integer: type_cast | fails ("LKG") | **2 of 14** fail (`LKG`, `UKG`) = 0.143 | Q8 |
| Join GV exam_marks → students on student_id | right_unique false, double_counts true, unsafe | right_unique **false**, double_counts **true** (the 10 marks of roll 000417 each hit both of its students rows), match 1.0 | Q9 |
| Join Sunrise exam_marks → students | many_to_one, match 1.0, safe | left_unique false, right_unique **true**, match **1.0**, no double count | Q9 |
| Term 2 GV exam_marks, Marks integer → decimal | type_widened, approved | **0 of 29,792** non-empty values fail; no leading zeros; 0 ID repeats | T2 |
| Term 2 GV students + House | column_added | **0** ID repeats over 2,051 rows; House only in the 50 new rows | T3 |
| Term 2 Sunrise students drops required DOB | column_removed, needs_review | design change only (term 2 has no Sunrise rows) | n/a |
| Term 2 Sunrise attendance, ID = Admission No | ID change, needs_review, id_unique fails | id_unique **89,280 of 90,000** | T4 |

## 2. Expected check results for each term 1 suggestion

Any check not named here passes with failed = 0. Sample rows are the lowest 10 in row order.

| Suggestion | Failing checks (checked / failed) | Other numbers worth pinning in tests | Decision | With the public fixtures' fixes (`TERM1_FIXES`) |
| --- | --- | --- | --- | --- |
| GV students | leading_zeros Roll_No 2001/2001; id_unique 2001/1 → [row 418] | type_cast Roll_No 2001/0; date_ambiguous Date_of_Birth 2001/801 and Admission_Date 2001/1147 (both pass) | needs_review | Roll_No text, Section in ID: id_unique 2001/0 → approved |
| GV classes | none | 40 rows; id_unique 40/0 | approved | |
| GV attendance | none (type_cast Date 250,000/125 passes) | Date failing rows start 3817, 7525, 7604, 9003, 9150, 12889, 13744, 14078, 14595, 17295; date_ambiguous 249,875/95,946 (passes) | approved | build 250,000 / 249,875 / 125 |
| GV exam_marks | type_cast Marks 20,000/160 → rows 225, 283, 391, 454, 529, 625, 633, 1002, 1035, 1311; id_unique 20,000/18,000 → rows 2, 3, 4, 5, 7, 8, 9, 10, 12, 13 | leading_zeros Marks and Max_Marks 0 | needs_review | `"AB"` empty, Subject + Exam in ID: Marks 19,840/0, id_unique 0 → approved; all 20,000 rows load |
| Sunrise students | none | DOB 720/0, date_ambiguous 720/284 (passes); id_unique 720/0 | approved | |
| Sunrise classes | type_cast Std 14/2 → rows 1, 2 | leading_zeros Std and Strength 0; id_unique 14/0 | needs_review | Std text → approved |
| Sunrise attendance | none | Att_Date 90,000/0, date_ambiguous 90,000/34,560 (passes); Present? is only `Y`/`N`; id_unique 90,000/0 | approved | row 1 reads `2026-06-15`, `true` |
| Sunrise exam_marks | date_ambiguous Exam_Date 8,640/8,640 → rows 1 to 10; not_empty Score 8,640/95 → rows 22, 99, 651, 690, 716, 804, 881, 1166, 1183, 1207 | type_cast Score 8,545/0; id_unique 8,640/0 | needs_review | Score can be empty; date_ambiguous is accepted by the approval → approved; all 8,640 rows load |

## 3. Findings

**The 125 bad GV attendance dates** (Q5, Q5b). All 125 are real dates written ISO-style, `YYYY-MM-DD`
(`2026-06-16`, first at row 3817), instead of `DD/MM/YYYY`. They fall on 83 different days, all real school days.
None of them repeats a `DD/MM/YYYY` row for the same student and day. So the exact-format rule rejects exactly these
125 rows at build time, and none of them could cause a duplicate_id. Every other Date is a well-formed `DD/MM/YYYY`
real date.

**Sunrise blank Scores and Std values** (Q8). The 95 blank Scores are `""` with the key present. They are spread
over all 12 subject/exam pairs (6 to 11 each), and 45 of them still carry a Remark (`Good` 20, `Needs practice` 13,
`Excellent` 12). Their `source_row`s:
`22,99,651,690,716,804,881,1166,1183,1207,1308,1394,1535,1620,1811,1874,1923,1954,2042,2227,2386,2400,2498,2536,2549,2698,2769,2788,2823,2827,2844,2942,2991,3057,3102,3258,3286,3462,3541,3591,3781,3833,3841,3888,3939,3980,4032,4205,4257,4311,4401,4516,4623,4786,4866,4885,5062,5163,5173,5276,5596,5784,5806,5808,6161,6522,6525,6554,6589,6661,6778,6827,6846,6877,6930,6974,6991,7185,7711,7739,7769,7868,7957,7976,7996,8000,8215,8246,8388,8405,8449,8567,8595,8606,8623`.
Std in `classes` is `LKG`, `UKG`, then `1` to `12`, one row each. In `students` it is only `6` to `10` (144 each).

**date_ambiguous for every date column** (Q4). Only Sunrise `Exam_Date` fails. Its 12 values are 06 to 11/07/2026
(Unit Test) and 05 to 10/10/2026 (Half Yearly). Read day-first, each exam runs over six consecutive days. Read
month-first, it would be one paper a month. A person can tell `DD/MM` is right; the check, rightly, cannot.

| Column | Format | type_cast failed | date_ambiguous checked / failed | Fails? |
| --- | --- | ---: | ---: | --- |
| GV students Date_of_Birth | DD/MM/YYYY | 0 of 2,001 | 2,001 / 801 | no |
| GV students Admission_Date | DD/MM/YYYY | 0 of 2,001 | 2,001 / 1,147 | no |
| GV attendance Date | DD/MM/YYYY | 125 of 250,000 | 249,875 / 95,946 | no |
| Sunrise students DOB | DD-MM-YYYY | 0 of 720 | 720 / 284 | no |
| Sunrise attendance Att_Date | DD-MM-YYYY | 0 of 90,000 | 90,000 / 34,560 | no |
| Sunrise exam_marks Exam_Date | DD/MM/YYYY | 0 of 8,640 | 8,640 / 8,640 | **yes** |

**(source_file, source_row) never repeats** in term 1 or term 2 (Q2, Q1). Repeats can only come from the public
test kit: `kit.add_rows` numbers `test.csv` rows from 1 on every call. That is why `raw_records.id` stays the final
tie-breaker (decision 4).

**Things that could make the rules ambiguous** (Q3, Q3b, Q4, Q5):

| Question | Finding |
| --- | --- |
| Single-digit day or month | None. Every date value is `NN/NN/NNNN` or `NN-NN-NNNN`, except the 125 GV `NNNN-NN-NN`. |
| Month names, month-name case | None. No suggestion uses `DD-Mon-YYYY`, and no date value contains a letter. |
| Stray or non-ASCII whitespace, Unicode digits | None. No key or value, in term 1 or term 2, has a character outside printable ASCII (0x20 to 0x7E). |
| Surrounding spaces, whitespace-only values | None. |
| Empty strings vs missing keys | No key is missing from any term 1 row. Empty strings only in Sunrise `Score` (95) and `Remarks` (4,943). After term 2, the 2,001 older GV student rows have no `House` key (missing = empty). |
| Non-string JSON values | None. |
| Values that collide once typed (`007` vs `7`) | None. GV Roll_No is always 6 digits. |
| Leading zeros outside IDs | None in Marks, Max_Marks, Score or Strength, so leading_zeros fires only on GV Roll_No. |
| Sort order | The database collation is `en_US.UTF-8`, so every `ORDER BY source_file` must say `COLLATE "C"`. Each term 1 dataset has one file. After term 2, `gv_new_admissions_nov.xlsx` sorts before `gv_students_2026.xlsx` (in both collations). |

So the seed data never exercises trimming, missing keys or Unicode. Those rules are covered only by our unit
tests and by the hidden tests' own `zz_` rows.

## 4. Term 2 (examined in a TEMP table, not loaded)

Term 2 adds two Green Valley files: `gv_marks_term2.xlsx` (10,000 rows, all `Exam = "Term 2"`, `Max_Marks = 100`)
and `gv_new_admissions_nov.xlsx` (50 rows, Roll_No `002001` to `002050`, with `House`). Nothing is added for Sunrise.
Neither file name exists in term 1, so term 1 plus term 2 is exactly what the loader would produce (T1).

- GV exam_marks, term 2 design (T2): 30,000 rows; Marks as decimal with `"AB"` empty: 29,792 checked, **0 failed**;
  2,014 values are halves (`65.5`), so kept as integer they would fail (6.8%). No leading zeros, 0 ID repeats.
  The only change from the term 1 version is Marks integer → decimal, so: type_widened, approved.
- GV students, term 2 design (T3): 2,051 rows, 0 repeats of Roll_No + Section; `House` present in 50 rows. With
  `can_be_empty` true, the change is column_added, which needs no person.
- Sunrise attendance, term 2 design (T4): ID = Admission No alone repeats in 89,280 of 90,000 rows (0.992).

## 5. Data observations (for the PR)

Three things in the seed that a school should hear about. The service flags each and changes none: we never delete,
merge or rewrite source rows.

- **Roll 000417 is one student entered twice.** It appears twice in `gv_students_2026.xlsx` (rows 417 and 418:
  sections A and C, everything else identical: Anika Patel, class 3, the same date of birth and admission date). Its
  10 marks belong to one student (5 subjects x 2 exams, like everyone else; 15 after term 2), so joining marks to students on Roll_No
  would count them twice. The kit's fix (Section in the ID) passes `id_unique` and loads both rows, so the duplicate
  survives the build; the join check is what catches it. Which section is right is a question for the school.
  Pinned by `tests/db/test_seed_joins.py::test_gv_marks_to_students_would_double_count`.
- **The 125 "bad" GV attendance dates are real dates in ISO format** (`2026-06-16`). Each is a single mark on a real
  school day, with no `DD/MM/YYYY` twin. The exact-format rule sets aside 125 genuine attendance marks; they are
  listed at `/rejected` and in the suggestion's stored failures, and `docs/api-notes.md` proposes several formats per
  date column.
- **95 Sunrise Scores are blank, and 45 of them still have a Remark** (12 of them `Excellent`). So a blank may not
  mean "absent". The approval (Score can be empty) loads them as null, which a report must not read as 0.

Other notes:
- **Sunrise exam dates are clearly day-first to a person.** Read that way, each exam runs over six consecutive days.
  Read month-first, it would be one paper a month. The flag is correct, and approving is the right call.
- **Otherwise the seed is spotless.** No missing keys (until term 2's `House`), no padding, no non-ASCII characters
  or non-string values, and `(source_file, source_row)` never repeats. So the trimming, Unicode and duplicate-row
  rules are exercised only by our own tests and the hidden tests' `zz_` rows. With no unusual whitespace in the
  data, decision 2's trim set stays as it is.
- **The database sorts with `en_US.UTF-8` by default**, so every ordering by file must say `COLLATE "C"`. After
  term 2, `gv_new_admissions_nov.xlsx` sorts before `gv_students_2026.xlsx`.

## Appendix: queries

Run with `psql "$DATABASE_URL" -X`. None of them writes to a permanent table.

```sql
-- Q1 inventory
SELECT tenant_id, dataset, source_file, count(*) AS rows, count(DISTINCT source_row) AS distinct_source_rows
FROM raw_records GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

-- Q2 (source_file, source_row) repeats: 0 rows
SELECT tenant_id, dataset, source_file, source_row, count(*)
FROM raw_records GROUP BY 1, 2, 3, 4 HAVING count(*) > 1;

-- Q3 value hygiene per key, keeping only keys with something to report (Sunrise Score and Remarks)
SELECT r.tenant_id, r.dataset, k.key, count(*) AS present,
       count(*) FILTER (WHERE jsonb_typeof(k.value) <> 'string')      AS non_string,
       count(*) FILTER (WHERE k.value #>> '{}' = '')                  AS empty_string,
       count(*) FILTER (WHERE k.value #>> '{}' ~ '^[ \t\n\r\f\v]+$')  AS whitespace_only,
       count(*) FILTER (WHERE k.value #>> '{}' ~ '^[ \t\n\r\f\v]|[ \t\n\r\f\v]$'
                          AND k.value #>> '{}' !~ '^[ \t\n\r\f\v]+$')  AS padded,
       count(*) FILTER (WHERE k.value #>> '{}' ~ '[^\x20-\x7E]')      AS outside_printable_ascii
FROM raw_records r CROSS JOIN LATERAL jsonb_each(r.row_data) k
GROUP BY 1, 2, 3
HAVING count(*) FILTER (WHERE jsonb_typeof(k.value) <> 'string' OR k.value #>> '{}' = ''
                          OR k.value #>> '{}' ~ '^[ \t\n\r\f\v]|[ \t\n\r\f\v]$|[^\x20-\x7E]') > 0
ORDER BY 1, 2, 3;

-- Q3b rows missing a key that other rows of the same dataset have: 0 rows
SELECT r.tenant_id, r.dataset, k.key, count(*) FILTER (WHERE NOT r.row_data ? k.key) AS rows_missing_key
FROM raw_records r
JOIN (SELECT DISTINCT tenant_id, dataset, jsonb_object_keys(row_data) AS key FROM raw_records) k USING (tenant_id, dataset)
GROUP BY 1, 2, 3 HAVING count(*) FILTER (WHERE NOT r.row_data ? k.key) > 0;

-- Q4 every date column: type_cast and date_ambiguous (exact shape + real calendar date, both readings)
WITH cols(tenant, ds, col, fmt) AS (VALUES
  ('green_valley', 'students',   'Date_of_Birth',  'DD/MM/YYYY'),
  ('green_valley', 'students',   'Admission_Date', 'DD/MM/YYYY'),
  ('green_valley', 'attendance', 'Date',           'DD/MM/YYYY'),
  ('sunrise',      'students',   'DOB',            'DD-MM-YYYY'),
  ('sunrise',      'attendance', 'Att_Date',       'DD-MM-YYYY'),
  ('sunrise',      'exam_marks', 'Exam_Date',      'DD/MM/YYYY')),
v AS (SELECT c.*, btrim(r.row_data ->> c.col, E' \t\n\r\f\v') AS x
      FROM cols c JOIN raw_records r ON r.tenant_id = c.tenant AND r.dataset = c.ds),
p AS (SELECT *, regexp_match(x, CASE fmt WHEN 'DD/MM/YYYY' THEN '^([0-9]{2})/([0-9]{2})/([0-9]{4})$'
                                         ELSE '^([0-9]{2})-([0-9]{2})-([0-9]{4})$' END) AS a
      FROM v),
n AS (SELECT *, a[1]::int AS d, a[2]::int AS m, a[3]::int AS y FROM p),      -- all six formats are day-first
f AS (SELECT *,
        y >= 1 AND m BETWEEN 1 AND 12 AND d BETWEEN 1 AND
          CASE WHEN m = 2 THEN 28 + (y % 4 = 0 AND (y % 100 <> 0 OR y % 400 = 0))::int
               WHEN m IN (4, 6, 9, 11) THEN 30 ELSE 31 END AS ok,            -- real date as written
        y >= 1 AND d BETWEEN 1 AND 12 AND m BETWEEN 1 AND
          CASE WHEN d = 2 THEN 28 + (y % 4 = 0 AND (y % 100 <> 0 OR y % 400 = 0))::int
               WHEN d IN (4, 6, 9, 11) THEN 30 ELSE 31 END AS ok_swapped     -- real date with day/month swapped
      FROM n)
SELECT tenant, ds, col, fmt,
       count(*) FILTER (WHERE x <> '')                    AS cast_checked,
       count(*) FILTER (WHERE x <> '' AND ok IS NOT TRUE) AS cast_failed,
       count(*) FILTER (WHERE ok)                         AS ambiguous_checked,
       count(*) FILTER (WHERE ok AND ok_swapped)          AS ambiguous_failed,
       max(d) FILTER (WHERE ok)                           AS max_day
FROM f GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3;

-- Q5 GV attendance Date shapes: 99/99/9999 249,875; 9999-99-99 125
SELECT regexp_replace(row_data ->> 'Date', '[0-9]', '9', 'g') AS shape, count(*),
       (array_agg(row_data ->> 'Date' ORDER BY source_row))[1:3] AS first_examples,
       (array_agg(source_row ORDER BY source_row))[1:3] AS first_rows
FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'attendance'
GROUP BY 1 ORDER BY 2 DESC;

-- Q5b ISO-shaped rows: 125 rows over 83 days; 0 also present as DD/MM/YYYY for the same student and day
WITH a AS (SELECT row_data ->> 'Roll_No' AS roll, row_data ->> 'Date' AS d
           FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'attendance')
SELECT count(*) AS iso_rows, count(DISTINCT d) AS iso_days,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM a b WHERE b.roll = a.roll
                          AND b.d = to_char(to_date(a.d, 'YYYY-MM-DD'), 'DD/MM/YYYY'))) AS also_in_dd_mm
FROM a WHERE d ~ '^[0-9]{4}-';

-- Q5c GV attendance ID (Roll_No, Date) repeats: 0
SELECT count(*) - count(DISTINCT (row_data ->> 'Roll_No', row_data ->> 'Date')) AS id_unique_failed
FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'attendance';

-- Q6 GV students: 2001 leading zeros; Roll_No repeats once at row 418; Roll_No + Section never repeats
WITH r AS (SELECT source_file, source_row, id, btrim(row_data ->> 'Roll_No', E' \t\n\r\f\v') AS roll,
                  btrim(row_data ->> 'Section', E' \t\n\r\f\v') AS section
           FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'students'),
o AS (SELECT *, row_number() OVER (PARTITION BY roll ORDER BY source_file COLLATE "C", source_row, id) AS nth FROM r)
SELECT count(*) FILTER (WHERE roll ~ '^[+-]?0[0-9]')                         AS leading_zeros_failed,
       count(*) FILTER (WHERE nth > 1)                                        AS id_unique_failed_roll_only,
       array_agg(source_file || ' row ' || source_row) FILTER (WHERE nth > 1) AS repeating_rows,
       count(*) - count(DISTINCT (roll, section))                             AS id_unique_failed_roll_section
FROM o;
-- rows 417 and 418 are the same student (name, DOB, admission date) listed in sections A and C
SELECT source_row, row_data FROM raw_records
WHERE tenant_id = 'green_valley' AND dataset = 'students' AND row_data ->> 'Roll_No' = '000417' ORDER BY source_row;

-- Q7 GV exam_marks: Marks 20,000 checked, 160 failed, all "AB", 0 leading zeros; ID repeats 18,000 vs 0
SELECT count(*) FILTER (WHERE x <> '')                              AS checked,
       count(*) FILTER (WHERE x <> '' AND x !~ '^[+-]?[0-9]+$')     AS failed,
       array_agg(DISTINCT x) FILTER (WHERE x !~ '^[+-]?[0-9]+$')    AS failing_values,
       count(*) FILTER (WHERE x ~ '^[+-]?0[0-9]')                   AS leading_zeros
FROM (SELECT btrim(row_data ->> 'Marks', E' \t\n\r\f\v') AS x FROM raw_records
      WHERE tenant_id = 'green_valley' AND dataset = 'exam_marks') s;
SELECT count(*) - count(DISTINCT row_data ->> 'Roll_No')                                            AS id_unique_failed_roll_only,
       count(*) - count(DISTINCT (row_data ->> 'Roll_No', row_data ->> 'Subject', row_data ->> 'Exam')) AS id_unique_failed_roll_subject_exam
FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'exam_marks';

-- Q8 Sunrise: Score 0 missing keys, 95 blank, 45 of those with a Remark; Std values in classes and students
SELECT count(*) FILTER (WHERE NOT row_data ? 'Score')                                  AS score_key_missing,
       count(*) FILTER (WHERE btrim(row_data ->> 'Score', E' \t\n\r\f\v') = '')        AS score_blank,
       count(*) FILTER (WHERE row_data ->> 'Score' = '' AND row_data ->> 'Remarks' <> '') AS blank_score_with_remark
FROM raw_records WHERE tenant_id = 'sunrise' AND dataset = 'exam_marks';
SELECT dataset, row_data ->> 'Std' AS std, count(*), (row_data ->> 'Std') ~ '^[+-]?[0-9]+$' AS converts_to_integer
FROM raw_records WHERE tenant_id = 'sunrise' AND dataset IN ('classes', 'students')
GROUP BY 1, 2 ORDER BY 1, 4, 2;

-- Q9 join simulation on raw rows (every row loads under the fixed term 1 designs; no empty keys on either side)
WITH sides(tenant, col) AS (VALUES ('green_valley', 'Roll_No'), ('sunrise', 'Admission No')),
l AS (SELECT s.tenant, btrim(r.row_data ->> s.col, E' \t\n\r\f\v') AS k
      FROM sides s JOIN raw_records r ON r.tenant_id = s.tenant AND r.dataset = 'exam_marks'),
rc AS (SELECT s.tenant, btrim(r.row_data ->> s.col, E' \t\n\r\f\v') AS k, count(*) AS n
       FROM sides s JOIN raw_records r ON r.tenant_id = s.tenant AND r.dataset = 'students' GROUP BY 1, 2),
lm AS (SELECT l.tenant, l.k, coalesce(rc.n, 0) AS matches FROM l LEFT JOIN rc USING (tenant, k))
SELECT tenant, count(*) AS left_rows,
       (SELECT sum(n) FROM rc WHERE rc.tenant = lm.tenant)              AS right_rows,
       count(*) = count(DISTINCT k)                                     AS left_unique,
       (SELECT bool_and(n = 1) FROM rc WHERE rc.tenant = lm.tenant)     AS right_unique,
       round(avg((matches > 0)::int), 4)                                AS match_rate,
       bool_or(matches > 1)                                             AS double_counts
FROM lm GROUP BY tenant ORDER BY tenant;
```

Term 2, in one psql session (the `TEMP` table disappears when the session ends):

```sql
-- T0 extract the COPY block the way seed/load_seed.py does, then load it into a TEMP table
\! gzip -dc seed/term_2/green_valley.sql.gz | sed -n '/^COPY raw_records/,/^\\\.$/p' | sed '1d;$d' > /tmp/term2.copy
CREATE TEMP TABLE t2 (id bigint GENERATED ALWAYS AS IDENTITY (START 10000000), tenant_id text, dataset text,
                      source_file text, source_row int, row_data jsonb);
\copy t2 (tenant_id, dataset, source_file, source_row, row_data) FROM '/tmp/term2.copy'

-- T1 inventory (2 files, 10,050 rows) and overlap with term 1 file names (0)
SELECT tenant_id, dataset, source_file, count(*) AS rows FROM t2 GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
SELECT count(*) AS overlapping_files FROM (SELECT DISTINCT tenant_id, dataset, source_file FROM t2) f
WHERE EXISTS (SELECT 1 FROM raw_records r WHERE (r.tenant_id, r.dataset, r.source_file) = (f.tenant_id, f.dataset, f.source_file));

-- T2 GV exam_marks, term 1 + term 2, term 2 design: 30,000 rows; 29,792 checked; 0 decimal failures;
--    2,014 would fail as integer; 0 leading zeros; 0 ID repeats
WITH m AS (SELECT row_data AS d, btrim(row_data ->> 'Marks', E' \t\n\r\f\v') AS x FROM raw_records
           WHERE tenant_id = 'green_valley' AND dataset = 'exam_marks'
           UNION ALL SELECT row_data, btrim(row_data ->> 'Marks', E' \t\n\r\f\v') FROM t2 WHERE dataset = 'exam_marks')
SELECT count(*) AS rows,
       count(*) FILTER (WHERE x NOT IN ('', 'AB'))                                                    AS marks_checked,
       count(*) FILTER (WHERE x NOT IN ('', 'AB') AND x !~ '^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)$')    AS decimal_failed,
       count(*) FILTER (WHERE x NOT IN ('', 'AB') AND x !~ '^[+-]?[0-9]+$')                           AS would_fail_as_integer,
       count(*) FILTER (WHERE x ~ '^[+-]?0[0-9]' OR d ->> 'Max_Marks' ~ '^[+-]?0[0-9]')              AS leading_zeros,
       count(*) - count(DISTINCT (d ->> 'Roll_No', d ->> 'Subject', d ->> 'Exam'))                    AS id_repeats
FROM m;

-- T3 GV students, term 1 + term 2, term 2 design: 2,051 rows; 0 ID repeats; House in 50 rows; new file sorts first
WITH s AS (SELECT source_file, row_data AS d FROM raw_records WHERE tenant_id = 'green_valley' AND dataset = 'students'
           UNION ALL SELECT source_file, row_data FROM t2 WHERE dataset = 'students')
SELECT count(*) AS rows,
       count(*) - count(DISTINCT (d ->> 'Roll_No', d ->> 'Section')) AS id_repeats,
       count(*) FILTER (WHERE d ? 'House')                           AS rows_with_house,
       array_agg(DISTINCT source_file COLLATE "C" ORDER BY source_file COLLATE "C") AS files_in_c_order
FROM s;

-- T4 Sunrise attendance, term 2 design (ID = Admission No only): 90,000 checked, 89,280 failed
SELECT count(*) AS checked, count(*) - count(DISTINCT row_data ->> 'Admission No') AS id_unique_failed
FROM raw_records WHERE tenant_id = 'sunrise' AND dataset = 'attendance';
```
