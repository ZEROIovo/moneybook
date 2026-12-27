"""
crypto.py — MoneyBook 加密层（密码本模块专用）

算法：
  - 密钥派生：PBKDF2-HMAC-SHA256，迭代 200000 次，随机 16 字节 salt
  - 加密：AES-256-GCM（带认证，防篡改）

存储格式（每条密文自己带 salt/nonce，可单独解密）：
  base64( salt(16) || nonce(12) || ciphertext || tag(16) )

主密码不落盘。校验方式：用主密码解一条「校验密文」，
解成功即密码正确；失败即密码错误。

重要：主密码丢失 = 已加密数据永久无法恢复（需求文档已写明并做 UI 提醒）。
"""

import os
import base64
import hashlib

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# ---------------------------------------------------------------
# 常量
# ---------------------------------------------------------------

PBKDF2_ITER = 200_000
SALT_LEN = 16
NONCE_LEN = 12

# 用来校验主密码是否正确的固定明文
VERIFY_PLAINTEXT = b"moneybook-master-password-check"


# ---------------------------------------------------------------
# 密钥派生
# ---------------------------------------------------------------

def derive_key(master_password: str, salt: bytes) -> bytes:
    """由主密码 + salt 派生 32 字节 AES 密钥。"""
    return hashlib.pbkdf2_hmac(
        "sha256",
        master_password.encode("utf-8"),
        salt,
        PBKDF2_ITER,
        dklen=32,
    )


# ---------------------------------------------------------------
# 加解密
# ---------------------------------------------------------------

def encrypt(plaintext: str, master_password: str) -> str:
    """加密字符串，返回 base64 文本（自带 salt / nonce）。"""
    if plaintext is None:
        return None
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = derive_key(master_password, salt)
    aes = AESGCM(key)
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    blob = salt + nonce + ct
    return base64.b64encode(blob).decode("ascii")


def decrypt(blob_b64: str, master_password: str) -> str:
    """解密 base64 文本，返回原始字符串。失败抛异常。"""
    if blob_b64 is None:
        return None
    try:
        blob = base64.b64decode(blob_b64.encode("ascii"))
    except Exception as e:
        raise ValueError("密文格式错误") from e
    if len(blob) < SALT_LEN + NONCE_LEN + 16:
        raise ValueError("密文长度不足")
    salt = blob[:SALT_LEN]
    nonce = blob[SALT_LEN:SALT_LEN + NONCE_LEN]
    ct = blob[SALT_LEN + NONCE_LEN:]
    key = derive_key(master_password, salt)
    aes = AESGCM(key)
    pt = aes.decrypt(nonce, ct, None)
    return pt.decode("utf-8")


# ---------------------------------------------------------------
# 主密码设置 / 校验
# ---------------------------------------------------------------

def make_verifier(master_password: str) -> str:
    """生成主密码校验密文，存库用于验证主密码。"""
    return encrypt(VERIFY_PLAINTEXT.decode("utf-8"), master_password)


def check_verifier(verifier_b64: str, master_password: str) -> bool:
    """校验主密码是否正确。"""
    try:
        return decrypt(verifier_b64, master_password) == VERIFY_PLAINTEXT.decode("utf-8")
    except Exception:
        return False
