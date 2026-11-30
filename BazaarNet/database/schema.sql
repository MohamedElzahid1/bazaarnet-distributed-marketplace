-- =====================================================================
--  BazaarNet - Distributed Online Marketplace
--  Distributed database schema (MariaDB 10.5+)
--
--  The database is split over THREE sites (nodes):
--    bazaar_central : global directory site (authentication fragment of
--                     the USER relation, sessions, region allocation
--                     catalog, 2PC coordinator log)
--    bazaar_node_a  : regional site A  (Greater Cairo, Giza, Upper Egypt)
--    bazaar_node_b  : regional site B  (Alexandria, Delta, Canal)
--
--  Fragmentation summary
--    USER        -> vertical fragmentation:
--                     user_directory (central)  = id, username, email,
--                                                 password hash, role, region
--                     accounts (regional)       = id, full name, balance
--                   + horizontal fragmentation of accounts by region
--    ITEM        -> derived horizontal fragmentation (stored on the site
--                   of the owner's account)
--    DEPOSIT     -> derived horizontal fragmentation (site of depositor)
--    TRANSACTION -> derived horizontal fragmentation on buyer site AND
--                   seller site (a row is stored on every site that takes
--                   part in the purchase) + local RANGE partitioning by year
--    CATEGORY    -> full replication on every site (small, read-mostly)
--
--  Each node can live on a different MariaDB server; only config.ini
--  needs to change. For a single-machine demo all three databases are
--  created on the same MariaDB server.
-- =====================================================================

SET NAMES utf8mb4;

-- ---------------------------------------------------------------------
--  SITE 0 : bazaar_central
-- ---------------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS bazaar_central
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE bazaar_central;

-- Allocation catalog: which regional site stores the data of a region
CREATE TABLE IF NOT EXISTS region_node_map (
    region      VARCHAR(40)  NOT NULL PRIMARY KEY,
    node_name   VARCHAR(20)  NOT NULL
) ENGINE=InnoDB;

-- Vertical fragment of USER holding identity / authentication attributes
CREATE TABLE IF NOT EXISTS user_directory (
    user_id          CHAR(36)     NOT NULL PRIMARY KEY,
    username         VARCHAR(30)  NOT NULL,
    email            VARCHAR(120) NOT NULL,
    password_hash    VARCHAR(255) NOT NULL,
    role             ENUM('USER','ADMIN') NOT NULL DEFAULT 'USER',
    region           VARCHAR(40)  NOT NULL,
    home_node        VARCHAR(20)  NOT NULL,
    failed_attempts  INT          NOT NULL DEFAULT 0,
    locked_until     DATETIME     NULL,
    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_username (username),
    UNIQUE KEY uq_email (email),
    KEY ix_home_node (home_node),
    CONSTRAINT fk_dir_region FOREIGN KEY (region) REFERENCES region_node_map(region)
) ENGINE=InnoDB;

-- Login sessions (only the SHA-256 hash of the token is stored)
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   CHAR(64)  NOT NULL PRIMARY KEY,
    user_id      CHAR(36)  NOT NULL,
    created_at   DATETIME  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at   DATETIME  NOT NULL,
    KEY ix_sess_user (user_id),
    CONSTRAINT fk_sess_user FOREIGN KEY (user_id) REFERENCES user_directory(user_id)
        ON DELETE CASCADE
) ENGINE=InnoDB;

-- Two-phase-commit coordinator log (durable decision record for recovery)
CREATE TABLE IF NOT EXISTS xa_log (
    xid           VARCHAR(64)  NOT NULL PRIMARY KEY,
    operation     VARCHAR(30)  NOT NULL,
    participants  VARCHAR(200) NOT NULL,
    decision      ENUM('COMMIT','ABORT') NOT NULL,
    completed     TINYINT(1)   NOT NULL DEFAULT 0,
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- Replicated table
CREATE TABLE IF NOT EXISTS categories (
    category_id  INT          NOT NULL PRIMARY KEY,
    name         VARCHAR(40)  NOT NULL UNIQUE
) ENGINE=InnoDB;

INSERT IGNORE INTO region_node_map (region, node_name) VALUES
    ('Cairo','node_a'), ('Giza','node_a'), ('Upper Egypt','node_a'),
    ('Alexandria','node_b'), ('Delta','node_b'), ('Canal','node_b');

-- ---------------------------------------------------------------------
--  SITE 1 : bazaar_node_a   (Greater Cairo, Giza, Upper Egypt)
-- ---------------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS bazaar_node_a
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE bazaar_node_a;

-- Replicated table
CREATE TABLE IF NOT EXISTS categories (
    category_id  INT          NOT NULL PRIMARY KEY,
    name         VARCHAR(40)  NOT NULL UNIQUE
) ENGINE=InnoDB;

-- Vertical fragment of USER holding the financial attributes,
-- horizontally fragmented by region
CREATE TABLE IF NOT EXISTS accounts (
    user_id     CHAR(36)      NOT NULL PRIMARY KEY,
    full_name   VARCHAR(80)   NOT NULL,
    balance     DECIMAL(12,2) NOT NULL DEFAULT 0.00,
    created_at  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_balance CHECK (balance >= 0)
) ENGINE=InnoDB;

-- Items: derived horizontal fragment (stored with the owner's account)
CREATE TABLE IF NOT EXISTS items (
    item_id        CHAR(36)      NOT NULL PRIMARY KEY,
    owner_id       CHAR(36)      NOT NULL,
    title          VARCHAR(100)  NOT NULL,
    description    VARCHAR(1000) NOT NULL DEFAULT '',
    category_id    INT           NOT NULL,
    price          DECIMAL(12,2) NOT NULL,
    quantity       INT           NOT NULL DEFAULT 1,
    status         ENUM('FOR_SALE','NOT_FOR_SALE','SOLD_OUT','REMOVED')
                                 NOT NULL DEFAULT 'FOR_SALE',
    source_txn_id  CHAR(36)      NULL,      -- set when the item was bought
    created_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP
                                 ON UPDATE CURRENT_TIMESTAMP,
    KEY ix_items_owner (owner_id),
    KEY ix_items_status (status, category_id),
    KEY ix_items_title (title),
    CONSTRAINT fk_items_owner FOREIGN KEY (owner_id) REFERENCES accounts(user_id),
    CONSTRAINT fk_items_cat   FOREIGN KEY (category_id) REFERENCES categories(category_id),
    CONSTRAINT chk_price CHECK (price > 0),
    CONSTRAINT chk_qty   CHECK (quantity >= 0)
) ENGINE=InnoDB;

-- Inventory movements (inventory management history)
CREATE TABLE IF NOT EXISTS inventory_log (
    log_id      BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
    item_id     CHAR(36)     NOT NULL,
    user_id     CHAR(36)     NOT NULL,
    change_qty  INT          NOT NULL,
    reason      ENUM('CREATE','RESTOCK','ADJUST','SALE','PURCHASE','REMOVE','RELIST','UNLIST')
                             NOT NULL,
    note        VARCHAR(200) NOT NULL DEFAULT '',
    created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_inv_user (user_id, created_at),
    KEY ix_inv_item (item_id)
) ENGINE=InnoDB;

-- Cash deposits: derived horizontal fragment, range-partitioned by year
CREATE TABLE IF NOT EXISTS deposits (
    deposit_id  CHAR(36)      NOT NULL,
    user_id     CHAR(36)      NOT NULL,
    amount      DECIMAL(12,2) NOT NULL,
    created_at  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (deposit_id, created_at),
    KEY ix_dep_user (user_id, created_at),
    CONSTRAINT chk_dep_amount CHECK (amount > 0)
) ENGINE=InnoDB
PARTITION BY RANGE COLUMNS (created_at) (
    PARTITION p2025 VALUES LESS THAN ('2026-01-01'),
    PARTITION p2026 VALUES LESS THAN ('2027-01-01'),
    PARTITION p2027 VALUES LESS THAN ('2028-01-01'),
    PARTITION pmax  VALUES LESS THAN (MAXVALUE)
);

-- Purchase transactions: stored on the buyer's site and on the seller's
-- site (one row if both are on the same site), range-partitioned by year
CREATE TABLE IF NOT EXISTS transactions (
    txn_id         CHAR(36)      NOT NULL,
    buyer_id       CHAR(36)      NOT NULL,
    seller_id      CHAR(36)      NOT NULL,
    buyer_node     VARCHAR(20)   NOT NULL,
    seller_node    VARCHAR(20)   NOT NULL,
    item_id        CHAR(36)      NOT NULL,   -- seller's item
    new_item_id    CHAR(36)      NOT NULL,   -- copy created for the buyer
    item_title     VARCHAR(100)  NOT NULL,
    category_id    INT           NOT NULL,
    quantity       INT           NOT NULL,
    unit_price     DECIMAL(12,2) NOT NULL,
    total          DECIMAL(12,2) NOT NULL,
    created_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (txn_id, created_at),
    KEY ix_txn_buyer (buyer_id, created_at),
    KEY ix_txn_seller (seller_id, created_at)
) ENGINE=InnoDB
PARTITION BY RANGE COLUMNS (created_at) (
    PARTITION p2025 VALUES LESS THAN ('2026-01-01'),
    PARTITION p2026 VALUES LESS THAN ('2027-01-01'),
    PARTITION p2027 VALUES LESS THAN ('2028-01-01'),
    PARTITION pmax  VALUES LESS THAN (MAXVALUE)
);

-- ---------------------------------------------------------------------
--  SITE 2 : bazaar_node_b   (Alexandria, Delta, Canal)
-- ---------------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS bazaar_node_b
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE bazaar_node_b;

-- Replicated table
CREATE TABLE IF NOT EXISTS categories (
    category_id  INT          NOT NULL PRIMARY KEY,
    name         VARCHAR(40)  NOT NULL UNIQUE
) ENGINE=InnoDB;

-- Vertical fragment of USER holding the financial attributes,
-- horizontally fragmented by region
CREATE TABLE IF NOT EXISTS accounts (
    user_id     CHAR(36)      NOT NULL PRIMARY KEY,
    full_name   VARCHAR(80)   NOT NULL,
    balance     DECIMAL(12,2) NOT NULL DEFAULT 0.00,
    created_at  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_balance CHECK (balance >= 0)
) ENGINE=InnoDB;

-- Items: derived horizontal fragment (stored with the owner's account)
CREATE TABLE IF NOT EXISTS items (
    item_id        CHAR(36)      NOT NULL PRIMARY KEY,
    owner_id       CHAR(36)      NOT NULL,
    title          VARCHAR(100)  NOT NULL,
    description    VARCHAR(1000) NOT NULL DEFAULT '',
    category_id    INT           NOT NULL,
    price          DECIMAL(12,2) NOT NULL,
    quantity       INT           NOT NULL DEFAULT 1,
    status         ENUM('FOR_SALE','NOT_FOR_SALE','SOLD_OUT','REMOVED')
                                 NOT NULL DEFAULT 'FOR_SALE',
    source_txn_id  CHAR(36)      NULL,      -- set when the item was bought
    created_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP
                                 ON UPDATE CURRENT_TIMESTAMP,
    KEY ix_items_owner (owner_id),
    KEY ix_items_status (status, category_id),
    KEY ix_items_title (title),
    CONSTRAINT fk_items_owner FOREIGN KEY (owner_id) REFERENCES accounts(user_id),
    CONSTRAINT fk_items_cat   FOREIGN KEY (category_id) REFERENCES categories(category_id),
    CONSTRAINT chk_price CHECK (price > 0),
    CONSTRAINT chk_qty   CHECK (quantity >= 0)
) ENGINE=InnoDB;

-- Inventory movements (inventory management history)
CREATE TABLE IF NOT EXISTS inventory_log (
    log_id      BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
    item_id     CHAR(36)     NOT NULL,
    user_id     CHAR(36)     NOT NULL,
    change_qty  INT          NOT NULL,
    reason      ENUM('CREATE','RESTOCK','ADJUST','SALE','PURCHASE','REMOVE','RELIST','UNLIST')
                             NOT NULL,
    note        VARCHAR(200) NOT NULL DEFAULT '',
    created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY ix_inv_user (user_id, created_at),
    KEY ix_inv_item (item_id)
) ENGINE=InnoDB;

-- Cash deposits: derived horizontal fragment, range-partitioned by year
CREATE TABLE IF NOT EXISTS deposits (
    deposit_id  CHAR(36)      NOT NULL,
    user_id     CHAR(36)      NOT NULL,
    amount      DECIMAL(12,2) NOT NULL,
    created_at  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (deposit_id, created_at),
    KEY ix_dep_user (user_id, created_at),
    CONSTRAINT chk_dep_amount CHECK (amount > 0)
) ENGINE=InnoDB
PARTITION BY RANGE COLUMNS (created_at) (
    PARTITION p2025 VALUES LESS THAN ('2026-01-01'),
    PARTITION p2026 VALUES LESS THAN ('2027-01-01'),
    PARTITION p2027 VALUES LESS THAN ('2028-01-01'),
    PARTITION pmax  VALUES LESS THAN (MAXVALUE)
);

-- Purchase transactions: stored on the buyer's site and on the seller's
-- site (one row if both are on the same site), range-partitioned by year
CREATE TABLE IF NOT EXISTS transactions (
    txn_id         CHAR(36)      NOT NULL,
    buyer_id       CHAR(36)      NOT NULL,
    seller_id      CHAR(36)      NOT NULL,
    buyer_node     VARCHAR(20)   NOT NULL,
    seller_node    VARCHAR(20)   NOT NULL,
    item_id        CHAR(36)      NOT NULL,   -- seller's item
    new_item_id    CHAR(36)      NOT NULL,   -- copy created for the buyer
    item_title     VARCHAR(100)  NOT NULL,
    category_id    INT           NOT NULL,
    quantity       INT           NOT NULL,
    unit_price     DECIMAL(12,2) NOT NULL,
    total          DECIMAL(12,2) NOT NULL,
    created_at     DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (txn_id, created_at),
    KEY ix_txn_buyer (buyer_id, created_at),
    KEY ix_txn_seller (seller_id, created_at)
) ENGINE=InnoDB
PARTITION BY RANGE COLUMNS (created_at) (
    PARTITION p2025 VALUES LESS THAN ('2026-01-01'),
    PARTITION p2026 VALUES LESS THAN ('2027-01-01'),
    PARTITION p2027 VALUES LESS THAN ('2028-01-01'),
    PARTITION pmax  VALUES LESS THAN (MAXVALUE)
);

-- ---------------------------------------------------------------------
--  Replicated reference data (same rows on every site)
-- ---------------------------------------------------------------------
INSERT IGNORE INTO bazaar_central.categories (category_id, name) VALUES (1,'Electronics'), (2,'Books'), (3,'Fashion'), (4,'Home & Kitchen'), (5,'Sports'), (6,'Toys'), (7,'Vehicles'), (8,'Other');
INSERT IGNORE INTO bazaar_node_a.categories (category_id, name) VALUES (1,'Electronics'), (2,'Books'), (3,'Fashion'), (4,'Home & Kitchen'), (5,'Sports'), (6,'Toys'), (7,'Vehicles'), (8,'Other');
INSERT IGNORE INTO bazaar_node_b.categories (category_id, name) VALUES (1,'Electronics'), (2,'Books'), (3,'Fashion'), (4,'Home & Kitchen'), (5,'Sports'), (6,'Toys'), (7,'Vehicles'), (8,'Other');

-- ---------------------------------------------------------------------
--  Application database account (least privilege: DML + XA recovery)
--  Change the password here AND in config.ini.
-- ---------------------------------------------------------------------
CREATE USER IF NOT EXISTS 'bazaar_app'@'localhost' IDENTIFIED BY 'Bazaar#2026';
CREATE USER IF NOT EXISTS 'bazaar_app'@'%' IDENTIFIED BY 'Bazaar#2026';
GRANT SELECT, INSERT, UPDATE, DELETE ON bazaar_central.* TO 'bazaar_app'@'localhost', 'bazaar_app'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON bazaar_node_a.*  TO 'bazaar_app'@'localhost', 'bazaar_app'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON bazaar_node_b.*  TO 'bazaar_app'@'localhost', 'bazaar_app'@'%';
-- XA RECOVER (used by the 2PC crash recovery) needs this privilege
GRANT BINLOG ADMIN ON *.* TO 'bazaar_app'@'localhost', 'bazaar_app'@'%';
FLUSH PRIVILEGES;
