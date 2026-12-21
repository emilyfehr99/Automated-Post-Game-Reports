"""
Sprite Goal Analyzer - Team Comparison Version
Analyzes sprite data for both teams and provides comparative statistics

Coordinate system (verified against live wsr.nhle.com sprite payloads):
  - Sprite x spans ~0..2400 px == NHL ice coords -100..+100 ft  => 12 px/ft
  - Sprite y spans ~0..1020 px == NHL ice coords -42.5..+42.5 ft => 12 px/ft
  - Center ice: (1200, 510); goal lines: right x=2268, left x=132 (89 ft out)
  - Blue lines: x=1500 (attacking right) / x=900 (attacking left) (+/-25 ft)
  - Goal mouth: 6 ft wide -> |y - 510| <= ~40 px at the goal line
  - Puck is entity id==1 with empty sweaterNumber/teamId; ~140 frames/clip
"""

import requests
import math
from typing import Dict, Optional

PX_PER_FT = 12.0
CENTER_X = 1200.0
CENTER_Y = 510.0
GOAL_LINE_X = {"right": 2268.0, "left": 132.0}
BLUE_LINE_X = {"right": 1500.0, "left": 900.0}
GOAL_MOUTH_HALF_WIDTH_PX = 45.0      # 6-ft goal + tracking slop
NET_FRONT_DEPTH_PX = 18.0 * PX_PER_FT  # 18 ft in front of goal line
NET_FRONT_BEHIND_PX = 2.0 * PX_PER_FT  # net extends ~2 ft past line
NET_FRONT_HALF_WIDTH_PX = 12.0 * PX_PER_FT  # +-12 ft around goal mouth center
POSSESSION_PX = 50.0                  # ~4.2 ft stick reach
ENTRY_AT_LINE_PX = 80.0               # ~6.7 ft
ENTRY_RECEIPT_PX = 100.0              # ~8.3 ft
PASS_RECEIPT_WINDOW = 15              # frames (~1.5 s at ~10 fps sprite rate)
GOALIE_SET_PX = 8.0 * PX_PER_FT       # ~8 ft from goal-line center = "set"


def _puck(frame):
    p = frame.get("onIce", {}).get("1")
    if p and "x" in p and "y" in p:
        return p
    return None


def _players(frame):
    return [p for p in frame.get("onIce", {}).values()
            if p.get("id") != 1 and p.get("sweaterNumber") not in ("", None)
            and "x" in p and "y" in p]


class SpriteGoalAnalyzer:
    """Analyzes all goals in a game using sprite tracking data - team comparison"""

    def __init__(self, game_data=None):
        self.game_data = game_data
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
            'Referer': 'https://www.nhl.com/',
        })
        self._sprite_cache = {}

    def distance(self, x1, y1, x2, y2):
        """Calculate Euclidean distance"""
        return math.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2)

    # ------------------------------------------------------------------
    # Fetching
    # ------------------------------------------------------------------
    def _sprite_url(self, season, game_id, event_id):
        return f'https://wsr.nhle.com/sprites/{season}/{game_id}/ev{event_id}.json'

    def get_sprite_data(self, game_id, event_id):
        """Fetch sprite data for a specific event with in-memory caching.

        Season is derived from the game id year; if that 404s (e.g. playoff
        games whose id year differs from the season label), try the prior
        season before giving up.
        """
        cache_key = f"{game_id}_{event_id}"
        if cache_key in self._sprite_cache:
            return self._sprite_cache[cache_key]
        try:
            year = int(str(game_id)[:4])
        except Exception:
            year = None
        seasons = []
        if year:
            seasons = [f"{year}{year + 1}", f"{year - 1}{year}"]
        else:
            try:
                from utils.season_utils import current_season_string
                seasons = [current_season_string()]
            except Exception:
                try:
                    from season_utils import current_season_string
                    seasons = [current_season_string()]
                except Exception:
                    from datetime import datetime
                    y = datetime.now().year
                    m = datetime.now().month
                    seasons = [f"{y}{y + 1}" if m >= 7 else f"{y - 1}{y}"]

        data = None
        for season in seasons:
            try:
                response = self.session.get(
                    self._sprite_url(season, game_id, event_id), timeout=4)
                if response.status_code == 200:
                    data = response.json()
                    break
            except Exception:
                continue
        self._sprite_cache[cache_key] = data
        return data

    def get_game_data(self, game_id):
        """Fetch game play-by-play data"""
        url = f'https://api-web.nhle.com/v1/gamecenter/{game_id}/play-by-play'
        try:
            resp = self.session.get(url, timeout=5)
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
        return None

    def get_game_landing(self, game_id):
        """Fetch game landing data for detailed period info"""
        url = f'https://api-web.nhle.com/v1/gamecenter/{game_id}/landing'
        try:
            return requests.get(url, timeout=5).json()
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Core geometry helpers (verified constants)
    # ------------------------------------------------------------------
    def _find_goal_crossing(self, sprite_data):
        """Locate the goal: last frame where the puck crosses a goal line
        inside the goal mouth. Returns dict(idx, side, x, y) or None."""
        prev = None
        best = None
        for i, frame in enumerate(sprite_data):
            puck = _puck(frame)
            if not puck:
                continue
            x, y = puck['x'], puck['y']
            if prev is not None:
                px, py = prev
                for side, gx in GOAL_LINE_X.items():
                    # crossing the line in either direction, inside mouth
                    if (px - gx) * (x - gx) < 0 and abs(y - CENTER_Y) <= GOAL_MOUTH_HALF_WIDTH_PX:
                        # interpolate crossing point on the goal line
                        t = (gx - px) / (x - px) if x != px else 0.0
                        cy = py + t * (y - py)
                        if abs(cy - CENTER_Y) <= GOAL_MOUTH_HALF_WIDTH_PX + 10:
                            best = {"idx": i, "side": side, "x": gx, "y": cy}
            prev = (x, y)
        return best

    def _goalie_ids(self, sprite_data, goal_side):
        """Return set of entity keys that are goalies: for each team, the
        skater nearest its own goal line at the last frame. Sprite data has
        no goalie flag, so proximity to the crease is the only signal."""
        if not sprite_data:
            return set()
        gx = GOAL_LINE_X[goal_side]
        last = sprite_data[-1]
        by_team = {}
        for key, p in last.get("onIce", {}).items():
            if p.get("id") == 1 or p.get("sweaterNumber") in ("", None):
                continue
            if "x" not in p or "y" not in p:
                continue
            tid = p.get("teamId")
            d = self.distance(p["x"], p["y"], gx, CENTER_Y)
            if tid not in by_team or d < by_team[tid][0]:
                by_team[tid] = (d, key)
        # Only the team defending this goal has its goalie near the line;
        # keep the single nearest player overall as the goalie.
        if not by_team:
            return set()
        nearest = min(by_team.values(), key=lambda t: t[0])
        return {nearest[1]} if nearest[0] < 20.0 * PX_PER_FT else set()

    def _net_front_count(self, sprite_data, goal):
        """Average number of skaters (goalies excluded) in the net-front
        zone during the ~40 frames before the goal crossing."""
        gx, side = goal["x"], goal["side"]
        s = 1.0 if side == "right" else -1.0
        x_lo = min(gx - s * NET_FRONT_DEPTH_PX, gx + s * NET_FRONT_BEHIND_PX)
        x_hi = max(gx - s * NET_FRONT_DEPTH_PX, gx + s * NET_FRONT_BEHIND_PX)
        y_lo, y_hi = CENTER_Y - NET_FRONT_HALF_WIDTH_PX, CENTER_Y + NET_FRONT_HALF_WIDTH_PX
        goalie_keys = self._goalie_ids(sprite_data, side)

        # ~2 s of approach at ~10 fps sprite rate
        start = max(0, goal["idx"] - 20)
        end = min(len(sprite_data), goal["idx"] + 3)
        counts = []
        for frame in sprite_data[start:end]:
            c = 0
            for key, p in frame.get("onIce", {}).items():
                if key in goalie_keys or p.get("id") == 1:
                    continue
                if p.get("sweaterNumber") in ("", None):
                    continue
                if "x" not in p or "y" not in p:
                    continue
                if x_lo <= p["x"] <= x_hi and y_lo <= p["y"] <= y_hi:
                    c += 1
            counts.append(c)
        return round(sum(counts) / len(counts), 1) if counts else 0.0

    def _release_point(self, sprite_data, goal, scoring_team_id=None):
        """Estimate shot release point.

        Primary: position of the scoring-team player at the last frame they
        controlled the puck before the goal crossing (~within 40 frames,
        ~4 s at ~10 fps) — the shot comes off that player's stick, so
        their position IS the release point. Fallback: puck position
        ~30 frames before the crossing."""
        idx = goal["idx"]
        if scoring_team_id is not None:
            for i in range(min(idx, len(sprite_data) - 1), max(0, idx - 40), -1):
                pid = self._possessor(sprite_data[i], scoring_team_id)
                if pid is not None:
                    for p in _players(sprite_data[i]):
                        if (p.get("playerId") or p.get("id")) == pid:
                            return (p["x"], p["y"])
        # fallback: puck ~30 frames before crossing
        fi = max(0, min(idx - 30, len(sprite_data) - 1))
        puck = _puck(sprite_data[fi])
        if puck:
            return (puck["x"], puck["y"])
        return None

    def analyze_shot_distance(self, sprite_data, scoring_team_id=None):
        """Shot distance in FEET: release point -> goal-line crossing."""
        goal = self._find_goal_crossing(sprite_data) if sprite_data else None
        if not goal:
            return 0
        release = self._release_point(sprite_data, goal, scoring_team_id)
        if not release:
            return 0
        px = self.distance(release[0], release[1], goal["x"], goal["y"])
        feet = px / PX_PER_FT
        return round(max(2.0, min(89.0, feet)), 1)

    def analyze_net_front_presence(self, sprite_data):
        """Average opponents+attackers (goalies excluded) in the net-front
        zone during the approach to the goal."""
        if not sprite_data or len(sprite_data) < 10:
            return 0
        goal = self._find_goal_crossing(sprite_data)
        if not goal:
            return 0
        return self._net_front_count(sprite_data, goal)

    # ------------------------------------------------------------------
    # Possession / passing
    # ------------------------------------------------------------------
    def _possessor(self, frame, scoring_team_id, dist_threshold=POSSESSION_PX):
        puck = _puck(frame)
        if not puck:
            return None
        best, bd = None, dist_threshold
        for p in _players(frame):
            if p.get("teamId") != scoring_team_id:
                continue
            d = self.distance(puck["x"], puck["y"], p["x"], p["y"])
            if d < bd:
                bd, best = d, p.get("playerId") or p.get("id")
        return best

    def analyze_passes(self, sprite_data, scoring_team_id=None):
        """Ordered list of scoring-team player ids controlling the puck.

        Counts possession changes between teammates only — opponent
        takeaways and loose-puck scrambles are ignored. Each sampled
        frame (~every 5) picks the closest teammate within stick reach;
        a control change only registers after 3 consecutive samples to
        suppress single-frame flicker.
        """
        if not sprite_data or scoring_team_id is None:
            return []
        sequence = []
        pending, pending_n = None, 0
        for frame in sprite_data[::5]:
            pid = self._possessor(frame, scoring_team_id)
            if pid is None:
                pending, pending_n = None, 0
                continue
            if pid == pending:
                pending_n += 1
                if pending_n >= 3 and (not sequence or sequence[-1] != pid):
                    sequence.append(pid)
            else:
                pending, pending_n = pid, 1
        # count final pending run
        if pending is not None and pending_n >= 3 and (not sequence or sequence[-1] != pending):
            sequence.append(pending)
        return sequence

    def analyze_pass_count(self, sprite_data, scoring_team_id):
        """Number of teammate-to-teammate possession changes (passes)."""
        seq = self.analyze_passes(sprite_data, scoring_team_id)
        # first entry is initial control, not a pass
        return max(0, len(seq) - 1)

    # ------------------------------------------------------------------
    # Zone entry classification
    # ------------------------------------------------------------------
    def analyze_zone_entry_count(self, sprite_data, scoring_team_id,
                                 period_defending_side, home_team_id):
        """Classify the scoring sequence's zone entry:
        CARRY (skater crosses with possession), PASS (puck crosses then is
        received), DUMP (crosses and isn't received promptly)."""
        if not sprite_data or len(sprite_data) < 10:
            return None

        is_home_scoring = (scoring_team_id == home_team_id)
        home_defends_right = (period_defending_side == 'right')
        if is_home_scoring:
            attacking_right = not home_defends_right
        else:
            attacking_right = home_defends_right
        blue_line_x = BLUE_LINE_X["right" if attacking_right else "left"]

        # --- clip already inside the offensive zone at frame 0 ---
        first_puck = _puck(sprite_data[0])
        if first_puck:
            fx = first_puck["x"]
            start_inside = (fx >= blue_line_x) if attacking_right else (fx <= blue_line_x)
        else:
            start_inside = False

        if start_inside:
            initial = self._possessor(sprite_data[0], scoring_team_id, 80)
            if initial:
                for i in range(1, min(PASS_RECEIPT_WINDOW, len(sprite_data))):
                    cur = self._possessor(sprite_data[i], scoring_team_id, 100)
                    if cur and cur != initial:
                        return 'pass'
                return 'carry'
            for i in range(1, min(PASS_RECEIPT_WINDOW, len(sprite_data))):
                if self._possessor(sprite_data[i], scoring_team_id, 100):
                    return 'pass'
            return 'dump'

        # --- standard blue-line crossing detection ---
        puck_positions = []
        for i, frame in enumerate(sprite_data):
            puck = _puck(frame)
            if puck:
                puck_positions.append({"frame": i, "x": puck["x"], "y": puck["y"]})

        for i in range(1, len(puck_positions)):
            prev_x, curr_x = puck_positions[i - 1]["x"], puck_positions[i]["x"]
            crossed = ((prev_x < blue_line_x <= curr_x) if attacking_right
                       else (prev_x > blue_line_x >= curr_x))
            if not crossed:
                continue
            entry_frame_idx = puck_positions[i]["frame"]
            curr_y = puck_positions[i]["y"]
            puck_pos = (curr_x, curr_y)

            # possession at the line -> carry
            closest = min(
                (self.distance(puck_pos[0], puck_pos[1], p["x"], p["y"])
                 for p in _players(sprite_data[entry_frame_idx])
                 if p.get("teamId") == scoring_team_id),
                default=float("inf"))
            if closest < ENTRY_AT_LINE_PX:
                return 'carry'

            # receipt within ~1-1.5 s -> pass, else dump
            for f_offset in range(1, PASS_RECEIPT_WINDOW + 1):
                fi = entry_frame_idx + f_offset
                if fi >= len(sprite_data):
                    break
                fut_puck = _puck(sprite_data[fi])
                if not fut_puck:
                    continue
                for p in _players(sprite_data[fi]):
                    if p.get("teamId") != scoring_team_id:
                        continue
                    if self.distance(fut_puck["x"], fut_puck["y"],
                                     p["x"], p["y"]) < ENTRY_RECEIPT_PX:
                        return 'pass'
            return 'dump'
        return None

    # ------------------------------------------------------------------
    # Goalie / traffic (kept for API compat; not used in team aggregation)
    # ------------------------------------------------------------------
    def _get_target_goal_x(self, sprite_data):
        """Determine target goal side from puck path. Returns 'right'/'left'
        for compatibility with callers expecting a side label."""
        if not sprite_data:
            return "right"
        for frame in reversed(sprite_data[-10:]):
            puck = _puck(frame)
            if puck and "x" in puck:
                return "right" if puck["x"] > CENTER_X else "left"
        return "right"

    def analyze_traffic_screens(self, sprite_data, scoring_team_id=None):
        """Opponents of the scoring team in the lane from release point to
        the goal line at the moment of release."""
        if not sprite_data or len(sprite_data) < 5 or scoring_team_id is None:
            return 0
        goal = self._find_goal_crossing(sprite_data)
        if not goal:
            return 0
        release = self._release_point(sprite_data, goal, scoring_team_id)
        if not release:
            return 0
        rx, ry = release
        gx, gy = goal["x"], goal["y"]
        frame = sprite_data[goal["idx"]]
        goalie_keys = self._goalie_ids(sprite_data, goal["side"])
        count = 0
        for key, p in frame.get("onIce", {}).items():
            if key in goalie_keys or p.get("id") == 1:
                continue
            if p.get("teamId") == scoring_team_id:
                continue
            if "x" not in p or "y" not in p:
                continue
            px, py = p["x"], p["y"]
            # within the release->goal corridor (with margin) and near the lane
            if min(rx, gx) - 30 <= px <= max(rx, gx) + 30:
                # lateral distance to the release->goal line
                dx, dy = gx - rx, gy - ry
                L2 = dx * dx + dy * dy
                if L2 > 0:
                    t = max(0.0, min(1.0, ((px - rx) * dx + (py - ry) * dy) / L2))
                    lx, ly = rx + t * dx, ry + t * dy
                    if self.distance(px, py, lx, ly) < 60:  # ~5 ft lane half-width
                        count += 1
        return count

    def analyze_goalie_status(self, sprite_data, scoring_team_id=None):
        """'Set' if the defending goalie is within ~8 ft of the goal-line
        center at the goal frame, else 'Out of Position'."""
        if not sprite_data:
            return "Unknown"
        goal = self._find_goal_crossing(sprite_data)
        if not goal:
            return "Unknown"
        frame = sprite_data[goal["idx"]]
        onice = frame.get("onIce", {})
        defending = None
        best = float("inf")

        # Prefer the entity _goalie_ids flagged as the defending goalie
        # (nearest to the goal line at the last frame) — a crashing
        # defender can sit closer to the crossing point than the goalie.
        for key in self._goalie_ids(sprite_data, goal["side"]):
            p = onice.get(key)
            if p and "x" in p and "y" in p:
                if scoring_team_id is not None and p.get("teamId") == scoring_team_id:
                    continue
                defending = p
                best = self.distance(p["x"], p["y"], goal["x"], CENTER_Y)
                break

        if defending is None:
            for key, p in onice.items():
                if p.get("id") == 1 or p.get("sweaterNumber") in ("", None):
                    continue
                if "x" not in p or "y" not in p:
                    continue
                if scoring_team_id is not None and p.get("teamId") == scoring_team_id:
                    continue
                d = self.distance(p["x"], p["y"], goal["x"], CENTER_Y)
                if d < best:
                    best, defending = d, p
        if defending is None:
            return "Unknown"
        return "Set" if best <= GOALIE_SET_PX else "Out of Position"

    # ------------------------------------------------------------------
    # Game-level aggregation
    # ------------------------------------------------------------------
    def analyze_game_goals_by_team(self, game_id, game_data=None,
                                   landing_data=None) -> Optional[Dict]:
        """Analyze all goals by team and return team comparison data"""
        if game_data is None:
            if self.game_data and isinstance(self.game_data, dict):
                game_data = self.game_data.get('play_by_play') or self.game_data
            else:
                game_data = self.get_game_data(game_id)
        elif isinstance(game_data, dict) and 'play_by_play' in game_data:
            game_data = game_data['play_by_play']

        if landing_data is None:
            if self.game_data and isinstance(self.game_data, dict) and 'landing' in self.game_data:
                landing_data = self.game_data['landing']
            else:
                landing_data = self.get_game_landing(game_id)

        if not game_data:
            return None

        away_team_id = game_data.get('awayTeam', {}).get('id')
        home_team_id = game_data.get('homeTeam', {}).get('id')
        away_abbrev = game_data.get('awayTeam', {}).get('abbrev', 'AWAY')
        home_abbrev = game_data.get('homeTeam', {}).get('abbrev', 'HOME')

        if not away_team_id or not home_team_id:
            return None

        # Map of period -> home team defending side (for zone-entry direction)
        period_sides = {}
        if landing_data and 'summary' in landing_data and 'scoring' in landing_data['summary']:
            for period_info in landing_data['summary']['scoring']:
                p_num = period_info.get('periodDescriptor', {}).get('number')
                goals_list = period_info.get('goals', [])
                if goals_list and p_num:
                    side = goals_list[0].get('homeTeamDefendingSide')
                    if side:
                        period_sides[p_num] = side

        goals = [p for p in game_data.get('plays', []) if p.get('typeDescKey') == 'goal']
        if not goals:
            return None

        team_stats = {
            tid: {
                'abbrev': ab,
                'net_front': [],
                'shot_dist': [],
                'entry_types': {'carry': 0, 'pass': 0, 'dump': 0},
                'total_entries': 0,
                'passes': [],
                'traffic_goals': 0,
                'total_goals': 0,
            }
            for tid, ab in ((away_team_id, away_abbrev), (home_team_id, home_abbrev))
        }

        for goal in goals:
            event_id = goal.get('eventId')
            scoring_team_id = goal.get('details', {}).get('eventOwnerTeamId')
            period_num = goal.get('periodDescriptor', {}).get('number')

            if scoring_team_id not in team_stats:
                continue
            stats = team_stats[scoring_team_id]
            stats['total_goals'] += 1
            details = goal.get('details', {})
            shot_type = str(details.get('shotType', '')).lower()

            sprite_data = self.get_sprite_data(game_id, event_id)
            if not sprite_data:
                # Official NHL PBP coordinates fallback (verified):
                # x in [-100,100] ft, goal line at |x| = 89 ft, goal centered y=0.
                x, y = details.get('xCoord'), details.get('yCoord')
                dist_ft = None
                if x is not None and y is not None:
                    dist_ft = math.sqrt((89 - abs(x)) ** 2 + y ** 2)
                    stats['shot_dist'].append(round(dist_ft, 1))
                is_traffic = (shot_type in ['tip-in', 'deflected', 'tip',
                                            'deflection', 'wrap-around', 'bat']
                              or (dist_ft is not None and dist_ft <= 12.0))
                if is_traffic:
                    stats['traffic_goals'] += 1
                a1 = details.get('assist1PlayerId')
                a2 = details.get('assist2PlayerId')
                stats['passes'].append((1 if a1 else 0) + (1 if a2 else 0))
                # assists are the only entry signal without sprite data
                n_ast = stats['passes'][-1]
                if n_ast >= 2:
                    stats['entry_types']['pass'] += 1
                else:
                    stats['entry_types']['carry'] += 1
                continue

            # ---- sprite path ----
            net_front = self.analyze_net_front_presence(sprite_data)
            stats['net_front'].append(net_front)
            is_traffic = (net_front >= 1.0 or shot_type in
                          ['tip-in', 'deflected', 'tip', 'deflection',
                           'wrap-around', 'bat'])
            if is_traffic:
                stats['traffic_goals'] += 1

            stats['shot_dist'].append(
                self.analyze_shot_distance(sprite_data, scoring_team_id))

            # zone entry direction
            side = period_sides.get(period_num)
            if not side:
                # Infer homeTeamDefendingSide for this period from the goal
                # itself: whoever attacks an end defends the other.
                #   home scores right / away scores left  -> home defends left
                #   home scores left  / away scores right -> home defends right
                crossing = self._find_goal_crossing(sprite_data)
                if crossing:
                    goal_right = crossing["side"] == "right"
                    home_scored = scoring_team_id == home_team_id
                    home_defends_left = (goal_right and home_scored) or \
                                        ((not goal_right) and not home_scored)
                    side = 'left' if home_defends_left else 'right'
            if side:
                entry_type = self.analyze_zone_entry_count(
                    sprite_data, scoring_team_id, side, home_team_id)
            else:
                entry_type = None

            if entry_type:
                stats['entry_types'][entry_type] += 1
                stats['total_entries'] += 1
            pass_count = self.analyze_pass_count(sprite_data, scoring_team_id)
            stats['passes'].append(pass_count)

        result = {}
        for team_id, stats in team_stats.items():
            traffic_pct = 0.0
            if stats['total_goals'] > 0:
                traffic_pct = min(100.0, round(
                    (stats['traffic_goals'] / stats['total_goals']) * 100, 1))
            result[team_id] = {
                'abbrev': stats['abbrev'],
                'total_goals': stats['total_goals'],
                'avg_net_front': round(
                    sum(stats['net_front']) / len(stats['net_front']), 1)
                if stats['net_front'] else 0.0,
                'net_front_traffic_pct': traffic_pct,
                'avg_shot_dist': round(
                    sum(stats['shot_dist']) / len(stats['shot_dist']), 1)
                if stats['shot_dist'] else 0.0,
                'entry_counts': stats['entry_types'],
                'avg_passes': round(
                    sum(stats['passes']) / len(stats['passes']), 1)
                if stats['passes'] else 0.0,
            }

        return {
            'away_team_id': away_team_id,
            'home_team_id': home_team_id,
            'stats': result,
        }

    def _movement_share(self, sprite_data):
        """Share of puck-path displacement that is longitudinal (east-west)
        vs lateral (north-south), in percent. 100 = pure east-west."""
        pts = []
        for frame in sprite_data:
            puck = _puck(frame)
            if puck:
                pts.append((puck["x"], puck["y"]))
        if len(pts) < 2:
            return None
        dx = sum(abs(pts[i + 1][0] - pts[i][0]) for i in range(len(pts) - 1))
        dy = sum(abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
        total = dx + dy
        if total <= 0:
            return None
        return dx / total * 100.0

    def analyze_goals(self) -> Dict:
        """Helper for the model pipeline to get structured sprite metrics"""
        if not self.game_data:
            return {}
        game_id = self.game_data.get('id')
        if not game_id:
            return {}

        result = self.analyze_game_goals_by_team(game_id)
        if not result:
            return {}

        away_id = result['away_team_id']
        home_id = result['home_team_id']
        away_stats = result['stats'].get(away_id, {})
        home_stats = result['stats'].get(home_id, {})

        # Per-team entry-type percentages (0-100) and real puck-path
        # movement shares, aggregated across that team's goal sprites.
        def _entry_pct(stats):
            counts = stats.get('entry_counts', {})
            total = sum(counts.values())
            if total <= 0:
                return {'carry': 0.0, 'pass': 0.0, 'dump': 0.0}
            return {k: round(counts.get(k, 0) / total * 100.0, 1)
                    for k in ('carry', 'pass', 'dump')}

        def _movement(stats_team_id):
            shares = []
            for goal in [p for p in (self.game_data.get('play_by_play') or
                                    self.game_data).get('plays', [])
                         if p.get('typeDescKey') == 'goal'
                         and p.get('details', {}).get('eventOwnerTeamId') == stats_team_id]:
                sd = self.get_sprite_data(game_id, goal.get('eventId'))
                if sd:
                    m = self._movement_share(sd)
                    if m is not None:
                        shares.append(m)
            if not shares:
                return {'east_west': 0.0, 'north_south': 0.0}
            ew = sum(shares) / len(shares)
            return {'east_west': round(ew, 1), 'north_south': round(100.0 - ew, 1)}

        return {
            'away': {
                'net_front_traffic_pct': away_stats.get('net_front_traffic_pct', 0.0),
                'avg_goal_distance': away_stats.get('avg_shot_dist', 0.0),
                'entry_type_share': _entry_pct(away_stats),
                'movement_metrics': _movement(away_id),
            },
            'home': {
                'net_front_traffic_pct': home_stats.get('net_front_traffic_pct', 0.0),
                'avg_goal_distance': home_stats.get('avg_shot_dist', 0.0),
                'entry_type_share': _entry_pct(home_stats),
                'movement_metrics': _movement(home_id),
            },
        }


if __name__ == "__main__":
    analyzer = SpriteGoalAnalyzer()
    result = analyzer.analyze_game_goals_by_team('2025020536')

    if result:
        print("Team Comparison:")
        for team_id, stats in result['stats'].items():
            print(f"\n{stats['abbrev']}:")
            print(f"  Avg Net-Front: {stats['avg_net_front']} players")
            print(f"  Net-Front Traffic %: {stats['net_front_traffic_pct']}%")
            print(f"  Avg Shot Dist: {stats['avg_shot_dist']} units")
            print(f"  Zone Entries: {stats['entry_counts']}")
            print(f"  Avg Passes: {stats['avg_passes']}")
    else:
        print("No data available")
