-- Turnover Center (TOC / Figgro ERP, SQL Server) -> SAT MART item feed.
-- Read-only. {PROFILE_ID} is replaced by "profile_id" from config.json.
--
-- TOC stores one row per product in ItemMaster and one row per BATCH in Stock
-- (each batch has its own MRP / sale rate / quantity). For the app we use:
--   price, mrp : the newest batch (Stock.SrNo DESC), exactly as TOC's own item
--                lists do: (Select Top 1 SRate From Stock Where ISrNo = i.SrNo Order by SrNo Desc)
--   stock      : sum of all batches (same as TOC's own ItemMaster.CurrStock fix-up)
--   brand      : Company.CompanyName   (ItemMaster.CompanySrNo)
--   barcode    : ItemMaster.BarCode, else the latest ItemCmpBar barcode (where TOC stores them)
--   group      : chosen by "category_from" in config.json ({CATEGORY_EXPR}):
--                  "auto"     -> Category, else Drug group (default; "NA" groups ignored)
--                  "category" -> GlobalVals.Data via ItemMaster.Category, DataCode 115 ("CategoryName" in TOC)
--                  "generic"  -> Generic.CompanyName via ItemMaster.DrugGroup ("DrugGroupName" in TOC)
--                Most SAT MART items (about 11,500 of 12,030) have neither; they sync with no
--                category and the owner assigns one in the dashboard.
-- Items with CompanySrNo = -5 are excluded, as in TOC's item lists.
WITH batch AS (
    SELECT s.ISrNo, s.MRP, s.SRate,
           ROW_NUMBER() OVER (
               PARTITION BY s.ISrNo
               ORDER BY s.SrNo DESC) AS rn
    FROM dbo.Stock s
),
qty AS (
    SELECT s.ISrNo, SUM(s.CurrStock) AS stock
    FROM dbo.Stock s
    GROUP BY s.ISrNo
)
SELECT
    CAST(CAST(im.SrNo AS bigint) AS nvarchar(20))             AS code,      -- TOC internal item no. (stable)
    LTRIM(RTRIM(im.ItemName))                                  AS name,
    -- ItemMaster.BarCode is almost always empty; TOC keeps scanned barcodes in
    -- ItemCmpBar (several per item possible). Use the most recently updated one.
    COALESCE(NULLIF(LTRIM(RTRIM(im.BarCode)), ''),
             (SELECT TOP 1 LTRIM(RTRIM(cb.BarCode)) FROM dbo.ItemCmpBar cb
               WHERE cb.ISrNo = im.SrNo AND cb.ProfileId = im.ProfileId
                 AND NULLIF(LTRIM(RTRIM(cb.BarCode)), '') IS NOT NULL
               ORDER BY cb.UpdatedOn DESC))                    AS barcode,
    {CATEGORY_EXPR}                                            AS [group],
    (SELECT TOP 1 c.CompanyName FROM dbo.Company c
      WHERE c.SrNo = im.CompanySrNo)                           AS brand,
    NULLIF(LTRIM(RTRIM(im.Pack)), '')                          AS unit,
    b.MRP                                                      AS mrp,
    b.SRate                                                    AS price,
    COALESCE(q.stock, im.CurrStock, 0)                         AS stock,
    TRY_CAST(NULLIF(im.GSTPer, '') AS float)                   AS gst,
    NULLIF(LTRIM(RTRIM(im.HSNCd)), '')                         AS hsn,       -- used to pick a category
    CAST(COALESCE(im.IsEcommerce, 0) AS int)                   AS ecommerce  -- 1 = marked for online sale in TOC
FROM dbo.ItemMaster im
LEFT JOIN batch b ON b.ISrNo = im.SrNo AND b.rn = 1
LEFT JOIN qty   q ON q.ISrNo = im.SrNo
WHERE im.ProfileId = {PROFILE_ID}
  AND NULLIF(LTRIM(RTRIM(im.ItemName)), '') IS NOT NULL
  AND (im.CompanySrNo IS NULL OR im.CompanySrNo <> -5)
  AND COALESCE(im.IStatus, '0') <> '1'   -- IStatus 1 = blocked placeholder items (e.g. "XXXX")
  {ECOMMERCE_FILTER}
