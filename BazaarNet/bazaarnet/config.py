"""Loads config.ini (server settings and the connection data of every node)."""
import configparser
import os
import sys
from dataclasses import dataclass


def base_dir() -> str:
    """Folder that holds config.ini and the web/ folder.

    When frozen with PyInstaller the executable's folder is used, otherwise
    the project root (one level above this package).
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_dir() -> str:
    """Folder with bundled read-only resources (web/ files)."""
    return getattr(sys, "_MEIPASS", base_dir())


@dataclass
class NodeConfig:
    name: str
    host: str
    port: int
    user: str
    password: str
    database: str


@dataclass
class Settings:
    host: str
    port: int
    https: bool
    session_minutes: int
    lock_wait_timeout: int
    nodes: dict          # name -> NodeConfig

    @property
    def regional_nodes(self):
        return sorted(n for n in self.nodes if n != "central")


def load_settings(path: str | None = None) -> Settings:
    path = path or os.environ.get("BAZAAR_CONFIG") or os.path.join(base_dir(), "config.ini")
    parser = configparser.ConfigParser(interpolation=None)
    if not parser.read(path, encoding="utf-8"):
        raise FileNotFoundError(f"Configuration file not found: {path}")

    nodes = {}
    for section in parser.sections():
        if section.startswith("node:"):
            s = parser[section]
            name = section.split(":", 1)[1]
            nodes[name] = NodeConfig(name, s.get("host", "127.0.0.1"), s.getint("port", 3306),
                                     s.get("user"), s.get("password", ""), s.get("database"))
    if "central" not in nodes:
        raise ValueError("config.ini must define a [node:central] section")

    srv = parser["server"] if parser.has_section("server") else {}
    return Settings(
        host=srv.get("host", "0.0.0.0"),
        port=int(srv.get("port", 5000)),
        https=str(srv.get("https", "false")).lower() == "true",
        session_minutes=int(srv.get("session_minutes", 120)),
        lock_wait_timeout=int(srv.get("lock_wait_timeout", 5)),
        nodes=nodes,
    )
