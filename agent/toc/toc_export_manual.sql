-- SAT MART: MANUAL export of items from Turnover Center (read-only).
-- Paste into SQL Server Management Studio (SSMS) on the shop PC, pick the
-- Turnover Center database (ERPDB_...), run, then save the results as CSV.
-- It only SELECTs item data. It changes nothing and reads no bills/customers.
--
-- STEP 1: run only this line first to see your shop's ProfileId:
--   SELECT ProfileId, FirmName FROM dbo.Profile;
-- STEP 2: if SAT MART's ProfileId is not 1, change the 1 in the last WHERE.
-- STEP 3: run the whole query below and save the results as CSV (with headers).
SET NOCOUNT ON;

WITH batch AS (
    SELECT s.ISrNo, s.MRP, s.SRate,
           ROW_NUMBER() OVER (PARTITION BY s.ISrNo ORDER BY s.SrNo DESC) AS rn
    FROM dbo.Stock s
),
qty AS (
    SELECT s.ISrNo, SUM(s.CurrStock) AS stock
    FROM dbo.Stock s
    GROUP BY s.ISrNo
)
SELECT
    CAST(CAST(im.SrNo AS bigint) AS nvarchar(20))                           AS code,
    LTRIM(RTRIM(im.ItemName))                                                AS name,
    -- ItemMaster.BarCode is almost always empty; TOC keeps scanned barcodes in
    -- ItemCmpBar (several per item possible). Use the most recently updated one.
    COALESCE(NULLIF(LTRIM(RTRIM(im.BarCode)), ''),
             (SELECT TOP 1 LTRIM(RTRIM(cb.BarCode)) FROM dbo.ItemCmpBar cb
               WHERE cb.ISrNo = im.SrNo AND cb.ProfileId = im.ProfileId
                 AND NULLIF(LTRIM(RTRIM(cb.BarCode)), '') IS NOT NULL
               ORDER BY cb.UpdatedOn DESC))                    AS barcode,
    COALESCE((SELECT TOP 1 ca.Data FROM dbo.GlobalVals ca WHERE ca.SrNo = TRY_CAST(im.Category AS int) AND ca.DataCode = 115),
             (SELECT TOP 1 NULLIF(g.CompanyName, 'NA') FROM dbo.Generic g WHERE g.SRNO = im.DrugGroup))  AS [group],
    (SELECT TOP 1 c.CompanyName FROM dbo.Company c WHERE c.SrNo = im.CompanySrNo) AS brand,
    NULLIF(LTRIM(RTRIM(im.Pack)), '')                                        AS unit,
    b.MRP                                                                    AS mrp,
    b.SRate                                                                  AS price,
    COALESCE(q.stock, im.CurrStock, 0)                                       AS stock,
    TRY_CAST(NULLIF(im.GSTPer, '') AS float)                                 AS gst,
    NULLIF(LTRIM(RTRIM(im.HSNCd)), '')                         AS hsn,       -- used to pick a category
    CAST(COALESCE(im.IsEcommerce, 0) AS int)                   AS ecommerce  -- 1 = marked for online sale in TOC
FROM dbo.ItemMaster im
LEFT JOIN batch b ON b.ISrNo = im.SrNo AND b.rn = 1
LEFT JOIN qty   q ON q.ISrNo = im.SrNo
WHERE im.ProfileId = 1317   -- SAT MART (from dbo.Profile)
  AND NULLIF(LTRIM(RTRIM(im.ItemName)), '') IS NOT NULL
  AND (im.CompanySrNo IS NULL OR im.CompanySrNo <> -5)
  AND COALESCE(im.IStatus, '0') <> '1'   -- IStatus 1 = blocked placeholder items (e.g. "XXXX")
ORDER BY name;
