"""版本化生成语言策略；引文、原文与协议标识始终保留。"""
import json
import sqlite3

DEFAULT = {"version": 1, "language": "zh-CN", "private_model_uid": ""}
OPTIONS = [
    {"id": "source", "label": "跟随来源"}, {"id": "zh-CN", "label": "简体中文"},
    {"id": "zh-TW", "label": "繁體中文"}, {"id": "en", "label": "English"},
    {"id": "ja", "label": "日本語"}, {"id": "ko", "label": "한국어"},
    {"id": "fr", "label": "Français"}, {"id": "de", "label": "Deutsch"},
    {"id": "es", "label": "Español"},
]


def read_value(db):
    try:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='output_language'").fetchone()
    except sqlite3.OperationalError as exc:
        if 'no such table' not in str(exc):
            raise
        return dict(DEFAULT)
    value = json.loads(row[0]) if row else dict(DEFAULT)
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('language'), str) or value.get('language') not in {item['id'] for item in OPTIONS} or not isinstance(value.get('private_model_uid'), str):
        from mica.core.primitives import WorkspaceError
        raise WorkspaceError('输出语言配置版本超出当前支持范围', 409)
    return value


def instruction(language):
    target = next((item['label'] for item in OPTIONS if item['id'] == language), '简体中文')
    target = '输入材料的主要语言' if language == 'source' else target
    return (f'【本次统一输出语言：{target}】此设置覆盖前文默认写作语言与创作者语言偏好。'
            '只对新生成的标题、摘要、理由、解释、正文和自然语言字段使用上述语言。'
            '不得翻译、重命名或变更JSON键、枚举、协议字段、领域匹配标识、URL、引用ID、'
            '标准/产品/版本名、数值单位、来源原文、逐字引文、key_points原文片段或证据位置。'
            '不改写作为输入的既有文档；只有用户明确要求改稿时才生成新正文。'
            '保持原有事实边界、相关性判断与结构化返回契约。')


# 本地证据回答的固定连接语不是引文，按策略本地渲染，不为此外发资料。
QA = {
    'zh-CN': ('在本地资料中找到 {count} 处相关内容。', '适用条件', '引文（第 {start}–{end} 行）', '当前已发布知识库中没有足以回答该问题的有效原文证据（unknown）。'),
    'zh-TW': ('在本機資料中找到 {count} 處相關內容。', '適用條件', '引文（第 {start}–{end} 行）', '目前已發布知識庫沒有足以回答此問題的有效原文證據（unknown）。'),
    'en': ('Found {count} relevant local passages.', 'Conditions', 'Quote (lines {start}–{end})', 'The published local knowledge base has insufficient verified evidence to answer this question (unknown).'),
    'ja': ('ローカル資料に関連箇所が {count} 件見つかりました。', '適用条件', '引用（{start}–{end} 行）', '公開済みのローカル知識には、この質問に答える十分な検証済み根拠がありません（unknown）。'),
    'ko': ('로컬 자료에서 관련 구절 {count}개를 찾았습니다.', '적용 조건', '인용 ({start}–{end}행)', '게시된 로컬 지식에 이 질문에 답할 충분한 검증 근거가 없습니다 (unknown).'),
    'fr': ('{count} passages pertinents trouvés dans les documents locaux.', 'Conditions', 'Citation (lignes {start}–{end})', 'La base locale publiée ne contient pas de preuves vérifiées suffisantes pour répondre (unknown).'),
    'de': ('{count} relevante Textstellen in lokalen Dokumenten gefunden.', 'Bedingungen', 'Zitat (Zeilen {start}–{end})', 'Die veröffentlichte lokale Wissensbasis enthält keine ausreichenden geprüften Belege für eine Antwort (unknown).'),
    'es': ('Se encontraron {count} pasajes relevantes en los documentos locales.', 'Condiciones', 'Cita (líneas {start}–{end})', 'La base local publicada no contiene pruebas verificadas suficientes para responder (unknown).'),
}

IDEA = {
    'zh-CN': ('解析《{title}》的变化与适用边界', '深度梳理：{title} 的机制与工程取舍', '基于已核验知识与真实变化生成', '历史知识综合', '建议补充独立对比样本或性能实测条件'),
    'zh-TW': ('解析《{title}》的變化與適用邊界', '深入梳理：{title} 的機制與工程取捨', '根據已核驗知識與實際變化產生', '歷史知識綜合', '建議補充獨立對照樣本或效能實測條件'),
    'en': ('Changes and applicability: {title}', 'Mechanisms and engineering trade-offs: {title}', 'Based on verified knowledge and observed changes', 'Historical knowledge synthesis', 'Add independent comparisons or measured performance conditions'),
    'ja': ('変更と適用範囲：{title}', '仕組みと工学的なトレードオフ：{title}', '検証済み知識と実際の変更に基づく', '過去の知識の統合', '独立比較または性能測定条件を補足してください'),
    'ko': ('변화와 적용 범위: {title}', '작동 원리와 공학적 절충: {title}', '검증된 지식과 실제 변화에 근거', '과거 지식 종합', '독립 비교나 성능 측정 조건을 추가하세요'),
    'fr': ('Évolutions et limites d’application : {title}', 'Mécanismes et compromis techniques : {title}', 'Fondé sur des connaissances vérifiées et des changements observés', 'Synthèse des connaissances antérieures', 'Ajouter des comparaisons indépendantes ou les conditions de mesure'),
    'de': ('Änderungen und Anwendungsgrenzen: {title}', 'Mechanismen und technische Abwägungen: {title}', 'Auf geprüften Erkenntnissen und tatsächlichen Änderungen aufgebaut', 'Synthese bisheriger Erkenntnisse', 'Unabhängige Vergleiche oder Messbedingungen ergänzen'),
    'es': ('Cambios y límites de aplicación: {title}', 'Mecanismos y compromisos técnicos: {title}', 'Basado en conocimientos verificados y cambios observados', 'Síntesis de conocimientos anteriores', 'Añadir comparaciones independientes o condiciones de medición'),
}

# 只用于新生成文档的标题和连接语，不对用户正文或已有文档做字符串替换。
TEMPLATE_KEYS = 'creation_studio research_memo comparison decision_record briefing impact qa_note context evidence pending question next conditions tradeoffs mechanism solutions quote source version local_constraints note warning no_compare comparable matrix missing draft_notice impact_event impact_advice appendix scope_local scope_public verdict distribution baseline open_questions unverified publication claims visibility line phase change status'.split()
TEMPLATE_ROWS = {
 'zh-CN': '创作草稿|调研备忘|方案对比|决策记录|专题讲义|影响复核修订|问答笔记|任务背景|资料摘录|待补充|研究问题|下一步|适用条件|技术取舍|原理与机制|备选方案|引文|来源|版本|本机约束|用户笔记|提示|适用条件不同，禁止直接比较优劣|同条件可对比|比较矩阵|待补证据|本地工作草稿；请核对证据与适用条件|触发事件|原定稿保持不变；请核对新证据后重新审计|可核验证据附录|仅限本机内部核对，包含私有资料|基于可公开出处生成|核验结论|分发决策|领域现状基线|开放问题|当前摘录未证实额外取舍；请补充独立证据|结构化知识发布页|关键论断|可见范围|行|阶段|变更|状态',
 'zh-TW': '創作草稿|研究備忘|方案比較|決策紀錄|專題講義|影響複核修訂|問答筆記|任務背景|資料摘錄|待補充|研究問題|下一步|適用條件|技術取捨|原理與機制|備選方案|引文|來源|版本|本機約束|使用者筆記|提示|適用條件不同，禁止直接比較優劣|同條件可比較|比較矩陣|待補證據|本機工作草稿；請核對證據與適用條件|觸發事件|原定稿保持不變；請核對新證據後重新審核|可核驗證據附錄|僅限本機內部核對，包含私人資料|依公開來源產生|核驗結論|分發決策|領域現況基線|開放問題|目前摘錄未證實額外取捨；請補充獨立證據|結構化知識發布頁|關鍵論斷|可見範圍|行|階段|變更|狀態',
 'en': 'Creative draft|Research memo|Comparison|Decision record|Briefing|Impact review revision|Q&A note|Task context|Evidence excerpts|To be completed|Research question|Next steps|Conditions|Trade-offs|Mechanism|Alternatives|Quote|Source|Version|Local constraints|User note|Notice|Conditions differ; do not rank the alternatives|Comparable under the same conditions|Comparison matrix|Evidence gaps|Local working draft; verify evidence and conditions|Trigger event|Keep the original release unchanged; verify new evidence before auditing again|Verifiable evidence appendix|Local review only; includes private material|Generated from public sources|Verification verdict|Distribution decision|Domain baseline|Open questions|Additional trade-offs remain unverified; add independent evidence|Structured knowledge release|Key assertions|Visibility|Lines|Phase|Change|Status',
 'ja': '創作草稿|調査メモ|比較|意思決定記録|解説資料|影響確認の改訂|質疑メモ|作業の背景|根拠の抜粋|要追記|調査課題|次の手順|適用条件|トレードオフ|仕組み|代替案|引用|出典|版|ローカル制約|利用者メモ|注意|条件が異なるため優劣を直接比較しない|同条件で比較可能|比較表|不足する根拠|ローカル草稿。根拠と適用条件を確認すること|発生イベント|原版は変更せず新しい根拠を確認して再監査すること|検証可能な根拠の付録|非公開資料を含むためローカル確認専用|公開出典に基づく|検証結果|配布判断|分野の基準|未解決の課題|追加のトレードオフは未検証。独立した根拠を追加すること|構造化知識の公開版|主要な主張|公開範囲|行|段階|変更|状態',
 'ko': '창작 초안|조사 메모|비교|결정 기록|해설 자료|영향 검토 개정|질의 메모|작업 배경|근거 발췌|보완 필요|연구 질문|다음 단계|적용 조건|절충점|작동 원리|대안|인용|출처|버전|로컬 제약|사용자 메모|알림|조건이 다르므로 우열을 직접 비교하지 마세요|동일 조건에서 비교 가능|비교 표|근거 공백|로컬 초안입니다. 근거와 적용 조건을 확인하세요|발생 사건|원본은 유지하고 새 근거 확인 후 다시 검토하세요|검증 가능한 근거 부록|비공개 자료가 포함된 로컬 검토 전용|공개 출처에 근거|검증 결과|배포 결정|분야 기준선|미해결 질문|추가 절충점은 미검증입니다. 독립 근거를 보완하세요|구조화 지식 게시물|핵심 주장|공개 범위|행|단계|변경|상태',
 'fr': 'Brouillon créatif|Note de recherche|Comparaison|Décision|Note de synthèse|Révision après impact|Note de questions-réponses|Contexte|Extraits probants|À compléter|Question de recherche|Étapes suivantes|Conditions|Compromis|Mécanisme|Solutions alternatives|Citation|Source|Version|Contraintes locales|Note personnelle|Attention|Conditions différentes : ne pas classer les solutions|Comparable sous les mêmes conditions|Matrice de comparaison|Preuves manquantes|Brouillon local : vérifier les preuves et les conditions|Événement déclencheur|Conserver la version initiale et vérifier les nouvelles preuves avant réexamen|Annexe de preuves vérifiables|Examen local uniquement : données privées|Fondé sur des sources publiques|Résultat de vérification|Décision de diffusion|Référence du domaine|Questions ouvertes|Compromis supplémentaires non vérifiés : ajouter des preuves indépendantes|Publication structurée de connaissances|Assertions clés|Visibilité|Lignes|Phase|Modification|Statut',
 'de': 'Kreativer Entwurf|Forschungsnotiz|Vergleich|Entscheidungsprotokoll|Kurzbericht|Revision nach Wirkungsprüfung|Fragenotiz|Aufgabenkontext|Belegauszüge|Zu ergänzen|Forschungsfrage|Nächste Schritte|Bedingungen|Abwägungen|Mechanismus|Alternativen|Zitat|Quelle|Version|Lokale Einschränkungen|Nutzernotiz|Hinweis|Unterschiedliche Bedingungen: keine Rangfolge ableiten|Unter gleichen Bedingungen vergleichbar|Vergleichsmatrix|Fehlende Belege|Lokaler Entwurf: Belege und Bedingungen prüfen|Auslösendes Ereignis|Originalfassung beibehalten und neue Belege vor erneuter Prüfung verifizieren|Anhang mit prüfbaren Belegen|Nur lokale Prüfung: enthält private Daten|Auf öffentlichen Quellen aufgebaut|Prüfergebnis|Verteilungsentscheidung|Fachliche Ausgangsbasis|Offene Fragen|Weitere Abwägungen sind ungeprüft: unabhängige Belege ergänzen|Strukturierte Wissensveröffentlichung|Kernaussagen|Sichtbarkeit|Zeilen|Phase|Änderung|Status',
 'es': 'Borrador creativo|Nota de investigación|Comparación|Registro de decisión|Informe breve|Revisión de impacto|Nota de preguntas y respuestas|Contexto|Extractos probatorios|Por completar|Pregunta de investigación|Próximos pasos|Condiciones|Compensaciones|Mecanismo|Alternativas|Cita|Fuente|Versión|Restricciones locales|Nota del usuario|Aviso|Las condiciones difieren: no ordenar las alternativas|Comparable bajo las mismas condiciones|Matriz comparativa|Pruebas pendientes|Borrador local: verificar pruebas y condiciones|Evento desencadenante|Conservar el original y verificar las nuevas pruebas antes de otra auditoría|Anexo de pruebas verificables|Solo revisión local: incluye material privado|Basado en fuentes públicas|Resultado de verificación|Decisión de distribución|Referencia del dominio|Preguntas abiertas|Las compensaciones adicionales no están verificadas: añadir pruebas independientes|Publicación estructurada de conocimiento|Afirmaciones clave|Visibilidad|Líneas|Fase|Cambio|Estado',
}


def template_words(language):
    return dict(zip(TEMPLATE_KEYS, TEMPLATE_ROWS.get(language, TEMPLATE_ROWS['zh-CN']).split('|'), strict=True))


def workspace_words(workspace):
    with workspace.connection() as db:
        return template_words(read_value(db)['language'])

PROFILE_LABELS = {
 'zh-CN': '当前任务|工作目标|角色|关注领域|知识深度|资料语言|待解决的问题|本机约束',
 'zh-TW': '目前任務|工作目標|角色|關注領域|知識深度|資料語言|待解決問題|本機約束',
 'en': 'Current task|Goal|Role|Domains|Depth|Source languages|Research question|Local constraints',
 'ja': '現在の課題|目標|役割|対象分野|知識の深さ|資料の言語|調査課題|ローカル制約',
 'ko': '현재 작업|목표|역할|관심 분야|지식 깊이|자료 언어|연구 질문|로컬 제약',
 'fr': 'Tâche actuelle|Objectif|Rôle|Domaines|Profondeur|Langues des sources|Question de recherche|Contraintes locales',
 'de': 'Aktuelle Aufgabe|Ziel|Rolle|Fachgebiete|Tiefe|Quellsprachen|Forschungsfrage|Lokale Einschränkungen',
 'es': 'Tarea actual|Objetivo|Rol|Áreas|Profundidad|Idiomas de las fuentes|Pregunta de investigación|Restricciones locales',
}
