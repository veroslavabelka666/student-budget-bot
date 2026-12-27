import re

import pymorphy3

morph = pymorphy3.MorphAnalyzer()


def tokens(text):
    # из текста достаёт слова (русские и английские буквы)
    return re.findall(r"[а-яёa-z]+", text.lower())


def lemma(word):
    # начальная форма слова: "хлеба" -> "хлеб"
    return morph.parse(word)[0].normal_form


def lemma_phrase(text):
    # начальная форма каждого слова во фразе
    return " ".join(lemma(t) for t in tokens(text))
