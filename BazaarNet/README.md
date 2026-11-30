# BazaarNet – Distributed Online Marketplace

Term project for 26COMP11H Distributed Systems. It is a client-server web
marketplace (Python/Flask) running on a distributed MariaDB database with
three sites. Purchases that span two sites are committed with the Two-Phase
Commit protocol (MariaDB XA).

## 1. Requirements
* Windows 10/11, macOS or Linux
* MariaDB 10.5 or newer (HeidiSQL is optional, for viewing the databases)
* Python 3.10 or newer

## 2. First-time setup (Windows)
1. Install the Python packages:
   `pip install -r requirements.txt`
2. Create the databases. Either:
   * double-click **setup_database.bat** and enter the MariaDB root password, **or**
   * open `database/schema.sql` in HeidiSQL, run it, then run
     `python tools\setup_database.py --skip-schema` to create the admin user.
3. Optional: double-click **seed_demo_data.bat** to add demo users and items.
4. Double-click **run_server.bat** and open <http://localhost:5000> in a browser.

| Account | Password | Notes |
|---|---|---|
| admin | Admin@2026 | Administrator: system reports |
| ahmed, mona | Demo@1234 | Demo users on site node_a (Cairo, Giza) |
| omar, sara | Demo@1234 | Demo users on site node_b (Alexandria, Delta) |

## 3. Running the sites on different machines
Run `database/schema.sql` on each MariaDB server. Then edit the
`[node:...]` sections of `config.ini` so each site points to its server
(host, port, user, password). Nothing else changes.

## 4. Tests
Set your MariaDB root password and run the tests:
```
set TEST_DB_PASSWORD=your_root_password
run_tests.bat
```
The tests create their own `bzt_*` databases, so the demo data is not touched.

## 5. Building the executable
Run `build_exe.bat`. It creates `dist\BazaarNetServer.exe`. Keep
`config.ini` in the same folder as the .exe.

## 6. Project layout
```
server.py                 entry point of the application server
config.ini                server settings and the address of every database site
bazaarnet/
  app.py                  Flask application, error handling, security headers
  api.py                  BZN/1.0 protocol end-points (/api/v1/...)
  protocol.py             message envelope and result codes
  security.py             password hashing, session tokens, input validation
  db.py                   connections to the sites, scatter-gather queries
  tpc.py                  Two-Phase Commit coordinator and crash recovery
  services/accounts.py    register, login, profile, deposits
  services/items.py       items and inventory management
  services/market.py      distributed search and purchase
  services/reports.py     user and system reports (distributed aggregation)
web/                      browser client (HTML, CSS, JavaScript)
database/schema.sql       distributed database schema (3 sites)
tools/                    database setup and demo-data scripts
tests/                    component and system tests (pytest)
```
