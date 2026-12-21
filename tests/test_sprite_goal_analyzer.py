import pytest
from analyzers.sprite_goal_analyzer import SpriteGoalAnalyzer


def _puck_frame(x, y):
    return {'onIce': {'1': {'id': 1, 'x': x, 'y': y, 'sweaterNumber': '', 'teamId': ''}}}


def test_goal_crossing_detection_right():
    analyzer = SpriteGoalAnalyzer()
    frames = [_puck_frame(2000, 510), _puck_frame(2260, 510), _puck_frame(2275, 505)]
    goal = analyzer._find_goal_crossing(frames)
    assert goal is not None
    assert goal['side'] == 'right'
    assert goal['x'] == 2268.0


def test_goal_crossing_detection_left():
    analyzer = SpriteGoalAnalyzer()
    frames = [_puck_frame(300, 510), _puck_frame(140, 510), _puck_frame(120, 505)]
    goal = analyzer._find_goal_crossing(frames)
    assert goal is not None
    assert goal['side'] == 'left'
    assert goal['x'] == 132.0


def test_no_crossing_outside_goal_mouth():
    analyzer = SpriteGoalAnalyzer()
    # crosses the line but 60px above the mouth (outside 6-ft goal)
    frames = [_puck_frame(2000, 430), _puck_frame(2275, 430)]
    assert analyzer._find_goal_crossing(frames) is None


def test_target_goal_side():
    analyzer = SpriteGoalAnalyzer()
    assert analyzer._get_target_goal_x([_puck_frame(2200, 500)]) == 'right'
    assert analyzer._get_target_goal_x([_puck_frame(180, 500)]) == 'left'


def test_sprite_goal_analyzer_traffic_bounds():
    mock_game_data = {
        'id': '2025020536',
        'awayTeam': {'id': 16, 'abbrev': 'CHI'},
        'homeTeam': {'id': 8, 'abbrev': 'MTL'},
        'plays': [
            {
                'typeDescKey': 'goal',
                'eventId': 101,
                'details': {
                    'eventOwnerTeamId': 16,
                    'xCoord': 80,
                    'yCoord': 5,
                    'shotType': 'Tip-In',
                    'assist1PlayerId': 1234
                }
            }
        ]
    }

    analyzer = SpriteGoalAnalyzer(game_data=mock_game_data)
    analyzer.get_sprite_data = lambda g, e: None

    res = analyzer.analyze_game_goals_by_team('2025020536', game_data=mock_game_data)
    assert res is not None
    chi_stats = res['stats'][16]
    assert chi_stats['total_goals'] == 1
    assert 0.0 <= chi_stats['net_front_traffic_pct'] <= 100.0
    # tip-in within 12 ft -> 100% traffic
    assert chi_stats['net_front_traffic_pct'] == 100.0


def test_analyze_goals_schema():
    mock_game_data = {
        'id': '2025020536',
        'awayTeam': {'id': 16, 'abbrev': 'CHI'},
        'homeTeam': {'id': 8, 'abbrev': 'MTL'},
        'plays': [
            {
                'typeDescKey': 'goal',
                'eventId': 101,
                'details': {
                    'eventOwnerTeamId': 16,
                    'xCoord': 80,
                    'yCoord': 5,
                    'shotType': 'Wrist',
                    'assist1PlayerId': 1234
                }
            }
        ]
    }
    analyzer = SpriteGoalAnalyzer(game_data=mock_game_data)
    analyzer.get_sprite_data = lambda g, e: None
    out = analyzer.analyze_goals()
    assert set(out.keys()) == {'away', 'home'}
    for side in ('away', 'home'):
        assert set(out[side].keys()) == {
            'net_front_traffic_pct', 'avg_goal_distance',
            'entry_type_share', 'movement_metrics'}
        assert set(out[side]['entry_type_share'].keys()) == {'carry', 'pass', 'dump'}
        assert set(out[side]['movement_metrics'].keys()) == {'east_west', 'north_south'}
        ew = out[side]['movement_metrics']
        # no sprite data -> 0/0 sentinel; with data the shares must sum to 100
        if ew['east_west'] or ew['north_south']:
            assert abs(ew['east_west'] + ew['north_south'] - 100.0) < 0.2
