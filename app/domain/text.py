"""Shared Chinese/ASCII text normalization and tokenization."""

import re
import unicodedata

PHRASES = {"集毛盒": "绒屑盒", "洗衣液": "洗涤剂", "滤网": "过滤网"}
ASCII = re.compile(r"[a-z0-9]{2,}")
CJK = re.compile(r"[㐀-鿿]+")


def normalize(text):
    output = unicodedata.normalize("NFKC", text).casefold()
    for raw, normalized in PHRASES.items():
        output = output.replace(raw, normalized)
    return output


def terms(text):
    text = normalize(text)
    tokens = set(ASCII.findall(text))
    for segment in CJK.findall(text):
        tokens.update(segment[index:index + 2] for index in range(len(segment) - 1))
    return tokens
