"""内置 0 模型检索与关联插件集合（导入即自动注册到 DEFAULT_REGISTRY）。"""

from mica.search.plugins.lexical import SqliteCatalogStore, SqliteFts5LexicalPlugin
from mica.search.plugins.processor import DefaultTextProcessor
from mica.search.plugins.ranker import Bm25BusinessRanker, MmrDiversityRanker
from mica.search.plugins.relation import MAX_RELATED_RESULTS, SqliteIdfRelationPlugin
from mica.search.plugins.vector import NullVectorPlugin

__all__ = [
    "Bm25BusinessRanker",
    "DefaultTextProcessor",
    "MAX_RELATED_RESULTS",
    "MmrDiversityRanker",
    "NullVectorPlugin",
    "SqliteCatalogStore",
    "SqliteFts5LexicalPlugin",
    "SqliteIdfRelationPlugin",
]
