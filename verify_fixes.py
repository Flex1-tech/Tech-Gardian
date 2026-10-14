from pathlib import Path
import sys

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# Test 1: rss_collector imports
try:
    import rss_collector
    print('rss_collector: OK')
except Exception as e:
    print(f'rss_collector: {type(e).__name__}: {e}')

# Test 2: scoring imports and function
try:
    import scoring
    result = scoring.normaliser_texte('Test ACCENTÉ')
    print(f'score normaliser_texte: "{result}"')
except Exception as e:
    print(f'scoring: {type(e).__name__}: {e}')

# Test 3: article_contract
try:
    from article_contract import normaliser_articles
    articles = [
        {'published': '13/10/2026', 'feed_source': 'Test', 'title': 'Test', 'summary': 'Test', 'relevance_score': '85.4', 'link': 'https://example.com'},
        {'title': None, 'score': 130, 'url': 'javascript:alert(1)', 'resume': None},
    ]
    result = normaliser_articles(articles)
    print(f'article_contract: {len(result)} articles normalized')
    print(f'  article 0 score: {result[0]["score"]}')
    print(f'  article 1 title: "{result[1]["titre"]}"')
    print(f'  article 1 url: "{result[1]["url"]}"')
except Exception as e:
    print(f'article_contract: {type(e).__name__}: {e}')