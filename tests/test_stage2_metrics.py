"""Тесты расчётных показателей этапа 2 (без ИИ): граммовки, качество фото, метрики, баллы."""
import pytest

from cafeparser.stage2.metrics import (
    best_dish_photo,
    compute_metrics,
    computed_scores,
    extract_weight_grams,
    photo_quality_score,
)
from helpers import s2_dish, s2_menu, s2_photo


# ---------- извлечение веса ----------


@pytest.mark.parametrize(
    "dish, expected",
    [
        # вес явно в названии
        (s2_dish(1, 'Суши сет "ХИТ" 800 грамм 24 шт', 1390.0), (800, "title")),
        (s2_dish(2, "Баранина 400гр", 650.0), (400, "title")),
        (s2_dish(3, "Соус на выбор 80 г", 110.0), (80, "title")),
        (s2_dish(4, "Шаурма с курицей", 295.0, description="Вес: 350 г Состав: курица, лаваш"),
         (350, "description_weight")),
        (s2_dish(5, "Кесадилья", 345.0, description="300 г\n\nКесадилья"), (300, "description")),
        (s2_dish(6, "Хачапури", 790.0, description="вес: 800 г", weight=600), (800, "description_weight")),
        (s2_dish(7, "X", 100.0, description="вес: более 1кг"), (1000, "description_weight")),
        (s2_dish(8, "X", 100.0, description="лёгкий салат", weight=200), (200, "vk_field")),
        (s2_dish(9, "X", 100.0, description="Порция 350-400 г"), (375, "description")),
        (s2_dish(10, "X", 100.0, description="Филе куриное, лаваш, лук марин 1,8 кг"), (1800, "description_kg")),
        # размер в названии + таблица весов по размерам в описании
        (s2_dish(11, "ПЕППЕРОНИ 30см", 569.0,
                 description="СОСТАВ: сыр, колбаски\n\nВЕС: 25 СМ - 350-400ГР\n 30СМ - 600-650Г\n 40СМ - 1000 - 1100Г\n\nДоставим"),
         (625, "description_size")),
        (s2_dish(12, "Пицца 40см", 729.0, description="ВЕС: 25СМ - 350-400Г\n 30СМ - 600-650Г\n 40СМ-1 КГ"), (1000, "description_size")),
        (s2_dish(13, "Пицца 30см", 650.0, description="ВЕС: 30СМ-650Г"), (650, "description_size")),
        # нет веса / мусор
        (s2_dish(14, "Вода", 100.0, description="Просто вода"), (None, None)),
        (s2_dish(15, "Пицца 30см", 500.0, description="Размер: 30см. Очень вкусная"), (None, None)),
        (s2_dish(16, "X", 100.0, description="щепотка 5 г соли"), (None, None)),
        (s2_dish(17, "X", 100.0, weight=0), (None, None)),
    ],
)
def test_extract_weight_grams(dish, expected):
    assert extract_weight_grams(dish) == expected


# ---------- качество фото по разрешению ----------


@pytest.mark.parametrize(
    "width, height, expected",
    [
        (1600, 1200, 9.2),
        (800, 600, 6.0),
        (720, 720, 7.0),
        (480, 480, 5.0),
        (300, 200, 1.7),      # меньшая сторона 200 px
        (1440, 1080, 8.8),    # меньшая сторона 1080 px
        (1440, 1440, 10.0),
        (2560, 1920, 10.0),
        (100, 100, 1.0),
        (500, None, None),
        (None, None, None),
    ],
)
def test_photo_quality_score(width, height, expected):
    assert photo_quality_score(width, height) == expected


def test_best_dish_photo_picks_largest_area():
    dish = s2_dish(1, "X", 100.0, photos=[s2_photo(400, 300), s2_photo(1200, 800), s2_photo(600, 600)])
    assert best_dish_photo(dish)["width"] == 1200
    assert best_dish_photo(s2_dish(2, "Y", 100.0)) is None


# ---------- метрики меню ----------


def test_compute_metrics_counts_and_shares():
    menu = s2_menu(
        "Кафе",
        "cafe",
        [
            s2_dish(1, "Шаурма", 300.0, description="Состав: курица, лаваш. Вес: 300 г", albums=["Шаурма"],
                    category="Шаурма", photos=[s2_photo(1600, 1200)]),
            s2_dish(2, "Пицца", 500.0, description="", albums=["Пицца"], category="Пицца",
                    photos=[s2_photo(600, 400)]),
            s2_dish(3, "Кола", 700.0, description="Просто описание без подробностей", albums=["Пицца"],
                    category="Пицца", weight=350, photos=[]),
            s2_dish(4, "Снят", 100.0, description="ккал 200", albums=[], category=None,
                    availability="removed", photos=[s2_photo(800, 800)]),
        ],
    )
    m = compute_metrics(menu)

    assert m["dishes_total"] == 4
    assert m["dishes_available"] == 3
    assert m["sections_count"] == 2
    assert m["sections"] == ["Пицца", "Шаурма"]
    assert m["categories_count"] == 2
    assert m["dishes_with_description"] == 3
    assert m["description_share"] == 0.75
    expected_avg_len = (
        len("Состав: курица, лаваш. Вес: 300 г") + len("Просто описание без подробностей") + len("ккал 200")
    ) / 3
    assert m["avg_description_length"] == round(expected_avg_len, 1)
    assert m["dishes_with_composition"] == 2  # "Состав" и "ккал"
    assert m["composition_share"] == 0.5
    assert m["dishes_with_weight"] == 2  # 300 из описания + 350 из поля VK
    assert m["weight_share"] == 0.5
    assert m["dishes_with_photo"] == 3
    assert m["photo_share"] == 0.75
    assert m["avg_photo_min_side"] == round((1200 + 400 + 800) / 3, 1)
    assert m["dishes_with_hd_photo"] == 2  # min-сторона >= 800: 1200 и 800
    assert m["avg_dishes_per_section"] == 2.0
    assert m["price_min"] == 100.0
    assert m["price_max"] == 700.0
    assert m["price_avg"] == 400.0
    assert m["price_median"] == 400.0
    assert m["avg_price_per_gram"] == 1.5  # 300/300 и 700/350


def test_compute_metrics_empty_menu_does_not_crash():
    m = compute_metrics(s2_menu("Пусто", "empty", []))
    assert m["dishes_total"] == 0
    assert m["description_share"] == 0.0
    assert m["avg_description_length"] == 0.0
    assert m["avg_photo_min_side"] is None
    assert m["price_avg"] is None
    assert m["avg_price_per_gram"] is None
    assert m["avg_dishes_per_section"] is None


def test_computed_scores_relative_and_absolute_scales():
    metrics_a = {
        "dishes_total": 200, "sections_count": 10, "description_share": 1.0,
        "avg_description_length": 300.0, "photo_share": 0.8, "avg_photo_min_side": 1200.0,
        "weight_share": 0.5, "composition_share": 0.4,
    }
    metrics_b = {
        "dishes_total": 100, "sections_count": 5, "description_share": 0.5,
        "avg_description_length": 100.0, "photo_share": 0.4, "avg_photo_min_side": 600.0,
        "weight_share": 0.25, "composition_share": 0.2,
    }
    scores_a = computed_scores(metrics_a, [metrics_a, metrics_b])
    scores_b = computed_scores(metrics_b, [metrics_a, metrics_b])

    assert scores_a["dishes"] == 10.0 and scores_b["dishes"] == 5.0
    assert scores_a["sections"] == 10.0 and scores_b["sections"] == 5.0
    assert scores_a["description_share"] == 10.0 and scores_b["description_share"] == 5.0
    assert scores_a["description_length"] == 10.0 and scores_b["description_length"] == 4.0
    assert scores_a["photo_share"] == 8.0 and scores_b["photo_share"] == 4.0
    assert scores_a["photo_resolution"] == 10.0 and scores_b["photo_resolution"] == 5.0
    assert scores_a["weight_share"] == 5.0 and scores_b["weight_share"] == 2.5
    assert scores_a["composition_share"] == 4.0 and scores_b["composition_share"] == 2.0
    assert scores_a["average"] == round((10 + 10 + 10 + 10 + 8 + 10 + 5 + 4) / 8, 2)
    assert scores_b["average"] == round((5 + 5 + 5 + 4 + 4 + 5 + 2.5 + 2) / 8, 2)
