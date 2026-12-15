"""Regressions for browsing, ranking, and preserving confirmed backups."""
from unittest.mock import patch

import pytest
from sqlalchemy import event

from app.v2.outfits import rules
from app.v2.wardrobe.models import ChildClothing, Clothing
from test_b_wardrobe_intake import child
from test_c_outfits import recommendation, wardrobe
from test_c_rules import item


def add_garments(client, root, kid, categories):
    with client.app.state.session_factory() as db:
        rows = [Clothing(family_id=int(root.split('/')[-1]), created_by=1, name=cat, category=cat,
                         thickness='medium', pattern='solid', colors=['white']) for cat in categories]
        db.add_all(rows)
        db.flush()
        db.add_all([ChildClothing(clothing_id=g.id, child_id=int(kid['id']), fit='fit') for g in rows])
        db.commit()
        return [str(g.id) for g in rows]


def test_list_and_outfit_context_do_not_query_owners_per_garment(client, engine, family_factory, auth):
    family, users = family_factory()
    root, headers = '/v2/families/' + family['id'], auth(users[0])
    kid = child(client, root, headers)

    def read(path, **params):
        selects = []
        def count(conn, cursor, sql, *args):
            if sql.startswith('SELECT'):
                selects.append(sql)
        event.listen(engine, 'before_cursor_execute', count)
        try:
            response = client.get(root + path, headers=headers, params={'child_id': kid['id'], **params})
            assert response.status_code == 200, response.text
            return response.json(), len(selects)
        finally:
            event.remove(engine, 'before_cursor_execute', count)

    first = add_garments(client, root, kid, ['top'])[0]
    _, few_wardrobe = read('/garments', limit=1)
    _, few_context = read('/outfits/context')
    rest = add_garments(client, root, kid, ['top'] * 59)
    page, many_wardrobe = read('/garments', limit=1)
    context, many_context = read('/outfits/context')
    assert page['total'] == page['family_total'] == len(context['garments']) == 60
    assert page['next_cursor'] == first and context['garments'][-1]['id'] == rest[-1]
    print('SELECTs (1, 60) wardrobe:', (few_wardrobe, many_wardrobe), 'context:', (few_context, many_context))
    assert many_wardrobe == few_wardrobe and many_context == few_context


def test_pagination_filters_couple_fit_with_child_and_count_all_active_owners(client, wardrobe):
    root, _, headers, first, garments = wardrobe
    second = child(client, root, headers, '二宝')
    for g in (garments[0], garments[3]):
        updated = client.put(root + '/garments/' + g['id'] + '/owners', headers=headers,
            json={'expected_version': g['version'], 'owners': [
                {'child_id': first['id'], 'fit': 'small'}, {'child_id': second['id'], 'fit': 'fit'}]})
        assert updated.status_code == 200

    def page(**params):
        response = client.get(root + '/garments', headers=headers,
                              params={'limit': 1, 'category': 'top', 'state': 'ready', **params})
        assert response.status_code == 200
        return response.json()

    assert page(child_id=first['id'], fit='fit', shared=True)['total'] == 0
    matched = page(child_id=second['id'], fit='fit', shared=True)
    assert matched['total'] == 2 and matched['family_total'] == len(garments)
    last = page(child_id=second['id'], fit='fit', shared=True, cursor=matched['next_cursor'])
    assert last['items'][0]['id'] == garments[3]['id'] and last['total'] == 2 and not last['next_cursor']
    assert client.delete(root + '/children/' + second['id'], headers=headers,
                         params={'expected_version': second['version']}).status_code == 204
    assert page(shared=True)['total'] == 0 and page(shared=False)['total'] == 2


def test_compatible_alternative_outside_first_hundred_keeps_partial_backup(client, wardrobe):
    root, _, headers, kid, garments = wardrobe
    target, spare = add_garments(client, root, kid, ['top', 'top'])
    # Lower-ranked target can only be found if compatibility is applied before truncation.
    add_garments(client, root, kid, ['bottom'] * 101)
    with client.app.state.session_factory() as db:
        db.get(Clothing, int(garments[0]['id'])).thickness = 'medium'
        db.get(Clothing, int(target)).thickness = 'unknown'
        db.commit()
    backup = {'mode': 'partial', 'items': [
        {'garment_id': spare, 'expected_version': 1, 'replaces_garment_id': target}]}
    result, _ = recommendation(client, root, headers, kid, backup=backup)
    assert target in [g['id'] for g in result['items']] and not result['missing']


@pytest.mark.parametrize('invalid', ['missing', 'stale'])
def test_invalid_backup_cannot_be_silently_dropped_or_updated(client, wardrobe, invalid):
    root, _, headers, kid, garments = wardrobe
    backup = {'mode': 'partial', 'items': [
        {'garment_id': garments[3]['id'], 'expected_version': garments[3]['version'],
         'replaces_garment_id': garments[0]['id']},
        {'garment_id': 9999 if invalid == 'missing' else garments[4]['id'],
         'expected_version': garments[4]['version'] + 1, 'replaces_garment_id': garments[1]['id']}]}
    result, _ = recommendation(client, root, headers, kid, backup=backup)
    assert not result['items'] and result['missing'][0]['code'] == 'BACKUP_REVIEW_REQUIRED'


def test_uncached_recommendation_ranks_once_and_reports_thickness_for_model_pick(client, wardrobe):
    root, _, headers, kid, garments = wardrobe
    known = add_garments(client, root, kid, ['top', 'bottom'])
    class ChooseUnknown:
        def recommend(self, payload):
            assert [i['id'] for i in payload['combinations'][0]] == known
            return {'garment_ids': [i['id'] for i in garments[:2]]}
    client.app.state.outfit_provider = ChooseUnknown()
    with patch.object(rules, 'options', wraps=rules.options) as rank:
        result, _ = recommendation(client, root, headers, kid)
        assert rank.call_count == 1
    assert result['source'] == 'model' and any(w['code'] == 'THICKNESS_UNKNOWN' for w in result['warnings'])


def test_top_hundred_keep_exact_score_length_and_id_order_with_fixed_and_excluded_items():
    tops = [item(i, 'top', colors=['blue' if i % 2 else 'white']) for i in range(1, 14)]
    bottoms = [item(i, 'bottom') for i in range(14, 29)]
    shoes = [item(29, 'shoes'), item(30, 'shoes')]
    fixed = item(31, 'accessory')
    weather = {'status': 'unknown'}
    styles = {'soft_natural': 1}
    expected = [[a, b, shoes[1], fixed] for a in tops for b in bottoms if a['id'] != '2']
    expected.sort(key=lambda combo: (-rules.score(combo, weather, {}, styles), len(combo),
                                     tuple(int(i['id']) for i in combo)))
    actual = rules.options(tops + bottoms + shoes + [fixed], 'daily', 24, weather, {}, styles,
                           locked_ids=[30, 31], excluded_ids=[2])
    assert actual == expected[:100]


def test_full_backup_is_not_recommended_as_main_and_invalid_full_backup_cannot_pass(client, wardrobe):
    root, _, headers, kid, garments = wardrobe
    backup = {'mode': 'full', 'items': [{'garment_id': g['id'], 'expected_version': g['version']}
                                        for g in garments[:2]]}
    result, _ = recommendation(client, root, headers, kid, backup=backup)
    assert result['items'] and {i['id'] for i in result['items']} != {g['id'] for g in garments[:2]}
    backup['items'].pop()
    result, _ = recommendation(client, root, headers, kid, backup=backup)
    assert not result['items'] and result['missing'][0]['code'] == 'BACKUP_REVIEW_REQUIRED'


@pytest.mark.parametrize(('categories', 'hint'), [
    (['top'], '下装'), (['bottom'], '上衣'), ([], '连体衣')
])
def test_missing_body_explains_how_to_complete_the_outfit(categories, hint):
    result = rules.generate([item(i, name) for i, name in enumerate(categories, 1)],
                            'daily', 24, {'status': 'unknown'}, {}, [])
    missing = next(m for m in result['missing'] if m['code'] == 'MISSING_BODY')
    assert hint in missing['message']
