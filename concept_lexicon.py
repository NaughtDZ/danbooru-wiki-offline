"""Shared Chinese/English concept -> Danbooru tag synonyms.

Used by /api/v1/concept (staged FTS) and by hybrid semantic search.
"""

CONCEPT_SYNONYMS = {
    "伪娘": ["trap", "otokonoko", "femboy", "crossdressing"],
    "男娘": ["femboy", "trap", "otokonoko"],
    "女装": ["crossdressing", "crossdress"],
    "少年": ["shota", "boy", "young_male", "male"],
    "正太": ["shota", "boy"],
    "少女": ["girl", "young_girl", "female"],
    "萝莉": ["loli", "little_girl"],
    "大叔": ["old_man", "mature_male"],
    "兽耳": ["animal_ears", "kemonomimi"],
    "白发": ["white_hair", "silver_hair"],
    "银发": ["silver_hair", "white_hair"],
    "黑发": ["black_hair"],
    "金发": ["blonde_hair", "blond_hair"],
    "红发": ["red_hair"],
    "蓝发": ["blue_hair"],
    "粉发": ["pink_hair"],
    "蓝眼": ["blue_eyes"],
    "红眼": ["red_eyes"],
    "绿眼": ["green_eyes"],
    "金眼": ["yellow_eyes", "golden_eyes"],
    "眼镜": ["glasses"],
    "泳装": ["swimsuit", "bikini"],
    "校服": ["school_uniform", "serafuku"],
    "女仆": ["maid", "maid_uniform"],
    "和服": ["kimono", "japanese_clothes"],
    "天使": ["angel", "angel_wings"],
    "恶魔": ["demon", "demon_girl"],
    "龙": ["dragon"],
    "猫耳": ["cat_ears", "nekomimi"],
    "猫娘": ["catgirl", "cat_ears", "cat_tail"],
    "机器人": ["robot", "android", "mecha"],
    "赛博": ["cyberpunk", "cybernetic"],
    "魔法": ["magic", "magic_user"],
    "剑": ["sword", "holding_sword"],
    "femboy": ["trap", "otokonoko", "crossdressing"],
    "trap": ["otokonoko", "femboy"],
    "shota": ["boy", "young_male"],
    "loli": ["little_girl"],
}

CONCEPT_STOP = {
    "中的", "角色", "人物", "图片", "画面", "一个", "那种", "这种", "风格", "类型",
    "的", "了", "和", "与", "或", "是", "在", "有", "个", "位", "名",
}
