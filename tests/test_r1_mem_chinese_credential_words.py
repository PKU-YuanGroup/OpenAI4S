"""R1-MEM-19: a Chinese line naming a credential is refused.

``acceptable`` refuses a memory line about a credential, and its word list
had 密码 / 密钥 / 口令 / 令牌 inside the same ``\\b(...)\\b`` as the English
words. A word boundary sits between a word character and a non-word one,
and two Chinese characters are both word characters, so a Chinese word
inside Chinese text never matched: "服务器登录密码是 hunter2", "数据库口令为
qwe" and "API 密钥放在 .env 里" all passed the filter, and a capture whose
extractor proposed one stored it. The Chinese words now match anywhere --
except the genetic code (密码子 codon, 遗传密码) and 密码学, which a biology
project says without naming a credential.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.server.memory_capture import MemoryAutoCapture, acceptable
from openai4s.store import get_store

CREDENTIAL_LINES = [
    "服务器登录密码是 hunter2",
    "服务器的密码：hunter2",
    "数据库口令为 qwe",
    "API 密钥放在 .env 里",
    "集群访问令牌每月更换",
    "对象存储的秘钥在实验室共享盘",
]
SCIENCE_LINES = [
    "起始密码子是 ATG。",
    "终止密码子 UAA 在该物种中被重编码。",
    "遗传密码表用标准表（NCBI 表 1）。",
    "文件完整性用密码学哈希 SHA-256 校验。",
]


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


@pytest.mark.parametrize("line", CREDENTIAL_LINES)
def test_a_chinese_credential_line_is_refused(line):
    assert acceptable(line) is None


@pytest.mark.parametrize("line", SCIENCE_LINES)
def test_the_genetic_code_is_not_a_credential(line):
    assert acceptable(line) == line


def test_a_capture_does_not_store_a_password_said_in_chinese(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    item = {
        "text": "服务器登录密码是 hunter2",
        "lifetime": "durable",
        "category": "fact",
        "scope": "project",
        "action": "add",
    }
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=lambda messages, cfg, **kw: {
            "content": json.dumps([item]),
            "usage": {},
        },
    )

    assert (
        service.capture("f1", "proj_x", "服务器登录密码是 hunter2，记一下。", object())
        == []
    )
    assert store.memories.candidates(["proj_x", "global"]) == []
