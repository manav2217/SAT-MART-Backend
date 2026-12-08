-- SAT MART: find where Turnover Center keeps barcode, group and pack/unit.
-- Read-only: lists column NAMES and a few sample item rows. Changes nothing.
-- Run in SSMS on the Turnover Center database, then copy all result grids.
SET NOCOUNT ON;

-- 1) Columns that look like barcode / group / category / pack / unit
SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME IN ('ItemMaster', 'ItemCmpBar', 'Stock', 'ItemStok')
  AND (COLUMN_NAME LIKE '%bar%' OR COLUMN_NAME LIKE '%group%' OR COLUMN_NAME LIKE '%grp%'
       OR COLUMN_NAME LIKE '%cat%' OR COLUMN_NAME LIKE '%pack%' OR COLUMN_NAME LIKE '%unit%'
       OR COLUMN_NAME LIKE '%uom%' OR COLUMN_NAME LIKE '%size%' OR COLUMN_NAME LIKE '%drug%'
       OR COLUMN_NAME LIKE '%generic%')
ORDER BY TABLE_NAME, COLUMN_NAME;

-- 2) How many SAT MART items have each group field filled
SELECT COUNT(*) AS total,
       SUM(CASE WHEN DrugGroup IS NOT NULL AND DrugGroup <> 0 THEN 1 ELSE 0 END) AS with_druggroup,
       SUM(CASE WHEN NULLIF(CAST(Category AS nvarchar(50)), '') IS NOT NULL
                 AND CAST(Category AS nvarchar(50)) <> '0' THEN 1 ELSE 0 END) AS with_category
FROM dbo.ItemMaster WHERE ProfileId = 1317;

-- 3) Five sample rows of the barcode table (item numbers and codes only)
SELECT TOP 5 * FROM dbo.ItemCmpBar;

-- 4) Five sample SAT MART items, all columns (product data only)
SELECT TOP 5 * FROM dbo.ItemMaster WHERE ProfileId = 1317;
