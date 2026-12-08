-- SAT MART: one-time READ-ONLY check of the Turnover Center database.
-- Shows profiles, how groups/brands are linked, and 10 sample items.
-- It reads item data only (no customers, bills or accounts) and changes nothing.
--
-- Run on the shop PC (replace server and database names):
--   sqlcmd -S .\SQL2012 -d ERPDB_xxxx -E -W -s "|" -i toc_check.sql -o toc_check_result.txt
SET NOCOUNT ON;

PRINT '== Profiles (shops/firms) in this database ==';
SELECT ProfileId, FirmName FROM dbo.Profile;

PRINT '== Items per profile ==';
SELECT ProfileId, COUNT(*) AS items,
       SUM(CASE WHEN IsEcommerce = 1 THEN 1 ELSE 0 END) AS marked_ecommerce
FROM dbo.ItemMaster GROUP BY ProfileId;

PRINT '== Which lookup gives sensible GROUP names? (top 15 each) ==';
PRINT '-- DrugGroup -> Generic';
SELECT TOP 15 g.CompanyName AS group_name, COUNT(*) AS items
FROM dbo.ItemMaster im JOIN dbo.Generic g ON g.SRNO = im.DrugGroup
GROUP BY g.CompanyName ORDER BY COUNT(*) DESC;
PRINT '-- Category -> GlobalVals (DataCode 115)';
SELECT TOP 15 ca.Data AS category_name, COUNT(*) AS items
FROM dbo.ItemMaster im JOIN dbo.GlobalVals ca ON ca.SrNo = im.Category AND ca.DataCode = 115
GROUP BY ca.Data ORDER BY COUNT(*) DESC;
PRINT '-- Items with a Category / a DrugGroup set';
SELECT SUM(CASE WHEN NULLIF(Category, '') IS NOT NULL THEN 1 ELSE 0 END) AS with_category,
       SUM(CASE WHEN DrugGroup IS NOT NULL AND DrugGroup <> 0 THEN 1 ELSE 0 END) AS with_druggroup,
       COUNT(*) AS total
FROM dbo.ItemMaster;
PRINT '-- ItemType (raw values)';
SELECT TOP 15 ItemType, COUNT(*) AS items FROM dbo.ItemMaster GROUP BY ItemType ORDER BY COUNT(*) DESC;
PRINT '-- CompanySrNo -> Company (brand?)';
SELECT TOP 15 c.CompanyName AS company_name, COUNT(*) AS items
FROM dbo.ItemMaster im JOIN dbo.Company c ON c.SrNo = im.CompanySrNo
GROUP BY c.CompanyName ORDER BY COUNT(*) DESC;

PRINT '== Items TOC hides from its own lists (CompanySrNo = -5): count + 5 names ==';
SELECT COUNT(*) AS items FROM dbo.ItemMaster WHERE CompanySrNo = -5;
SELECT TOP 5 ItemName FROM dbo.ItemMaster WHERE CompanySrNo = -5;

PRINT '== IStatus values (to hide inactive items) ==';
SELECT TOP 15 IStatus, COUNT(*) AS items FROM dbo.ItemMaster GROUP BY IStatus ORDER BY COUNT(*) DESC;

PRINT '== 10 sample items with their batches ==';
SELECT TOP 10 CAST(im.SrNo AS bigint) AS SrNo, im.ItemCode, im.ItemName, im.Pack, im.BarCode,
       im.CurrStock, im.GSTPer, im.TMrp, im.TSalesRate,
       (SELECT COUNT(*) FROM dbo.Stock s WHERE s.ISrNo = im.SrNo) AS batches,
       (SELECT TOP 1 s.MRP   FROM dbo.Stock s WHERE s.ISrNo = im.SrNo ORDER BY s.SrNo DESC) AS last_mrp,
       (SELECT TOP 1 s.SRate FROM dbo.Stock s WHERE s.ISrNo = im.SrNo ORDER BY s.SrNo DESC) AS last_srate
FROM dbo.ItemMaster im
WHERE im.CurrStock > 0
ORDER BY im.UpdatedOn DESC;
