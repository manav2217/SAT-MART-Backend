-- SAT MART: create a READ-ONLY SQL login for the sync agent.
-- Run ONCE on the shop's SQL Server by someone with admin rights (sa), e.g. in
-- SQL Server Management Studio. Replace the database name and choose a strong password.
-- The login can only READ these 7 tables: it cannot change, delete or see anything else
-- (no customers, bills, accounts or users).

CREATE LOGIN satmart_sync WITH PASSWORD = 'CHANGE-TO-A-LONG-RANDOM-PASSWORD', CHECK_POLICY = ON;
GO
USE [ERPDB_xxxx];   -- <- your Turnover Center database name
GO
CREATE USER satmart_sync FOR LOGIN satmart_sync;
GRANT SELECT ON dbo.ItemMaster TO satmart_sync;
GRANT SELECT ON dbo.Stock      TO satmart_sync;
GRANT SELECT ON dbo.Company    TO satmart_sync;
GRANT SELECT ON dbo.Generic    TO satmart_sync;
GRANT SELECT ON dbo.Profile    TO satmart_sync;
GRANT SELECT ON dbo.ItemCmpBar TO satmart_sync;
GRANT SELECT ON dbo.GlobalVals TO satmart_sync;
GRANT SELECT ON dbo.ItemCmpBar TO satmart_sync;
GO
