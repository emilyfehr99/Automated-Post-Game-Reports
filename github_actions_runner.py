"""
GitHub Actions Runner for Automatic NHL Report Posting
Optimized for scheduled execution in GitHub Actions environment
"""

import sys, os
_module_dirs = ['models', 'analyzers', 'scrapers', 'utils']
_base_dir = os.path.dirname(os.path.abspath(__file__))
for _d in _module_dirs:
    _p = os.path.join(_base_dir, _d)
    if _p not in sys.path:
        sys.path.insert(0, _p)


import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
import pytz
from nhl_api_client import NHLAPIClient
from twitter_poster import TwitterPoster
from x_cookie_poster import XCookiePoster
from discord_poster import DiscordPoster
from twitter_config import TEAM_HASHTAGS, TWITTER_API_KEY
from improved_self_learning_model_v2 import ImprovedSelfLearningModelV2
from correlation_model import CorrelationModel
from pdf_report_generator import PostGameReportGenerator
from goalie_stats_builder import GoalieStatsBuilder
from team_advanced_metrics_builder import TeamAdvancedMetricsBuilder
import json
import subprocess
import numpy as np


class GitHubActionsRunner:
    def __init__(self):
        """Initialize the GitHub Actions runner"""
        self.client = NHLAPIClient()
        self.processed_games_file = Path('processed_games.json')
        self.processed_games = self.load_processed_games()
        self.learning_model = ImprovedSelfLearningModelV2()
        self.corr_model = CorrelationModel()
        self.report_generator = PostGameReportGenerator()
        self.discord_poster = DiscordPoster() # Initialize Discord poster
        self.goalie_builder = GoalieStatsBuilder()
        self.team_metrics_builder = TeamAdvancedMetricsBuilder()
        from season_utils import get_team_stats_path
        self.team_stats_file = get_team_stats_path()
        self.posted_tweets_file = Path('posted_tweets.json')
        
    def load_processed_games(self):
        """Load previously processed game IDs"""
        file_path = str(self.processed_games_file.absolute())
        print(f"🔍 Looking for processed_games.json at: {file_path}")
        if self.processed_games_file.exists():
            try:
                with open(self.processed_games_file, 'r') as f:
                    data = json.load(f)
                    games = set(data.get('games', []))
                    print(f"✅ Loaded {len(games)} processed games from file")
                    if games:
                        print(f"   Games: {sorted(list(games))[:10]}...")  # Show first 10
                    return games
            except Exception as e:
                print(f"⚠️  Could not load processed games: {e}")
                import traceback
                traceback.print_exc()
        else:
            print(f"⚠️  processed_games.json not found at {file_path}")
        return set()
    
    def save_processed_games(self):
        """Save processed game IDs deterministically"""
        try:
            file_path = str(self.processed_games_file.absolute())
            if self.processed_games_file.exists():
                try:
                    with open(self.processed_games_file, 'r') as f:
                        disk_games = set(json.load(f).get('games', []))
                        self.processed_games.update(disk_games)
                except Exception:
                    pass
            with open(self.processed_games_file, 'w') as f:
                json.dump({'games': sorted(list(self.processed_games))}, f, indent=2)
            print(f"💾 Saved {len(self.processed_games)} processed games to {file_path}")
        except Exception as e:
            print(f"⚠️  Could not save processed games: {e}")
            import traceback
            traceback.print_exc()
    
    def _load_posted_tweets(self):
        """Load the tweet ledger. Never return an empty dict over an unreadable file."""
        if not self.posted_tweets_file.exists():
            return {}
        raw = self.posted_tweets_file.read_text()
        if "<<<<<<<" in raw or ">>>>>>>" in raw:
            raw = "\n".join(
                line for line in raw.splitlines()
                if not line.startswith("<<<<<<<")
                and not line.startswith("=======")
                and not line.startswith(">>>>>>>")
            )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            print(f"❌ posted_tweets.json is unreadable ({e}); refusing to overwrite it.")
            return None
        return data if isinstance(data, dict) else {}

    def save_tweet_id(self, game_id, tweet_id, description):
        """Save Tweet ID for later reposting"""
        try:
            data = self._load_posted_tweets()
            if data is None:
                return
            
            # Get today's date (Central)
            central_tz = pytz.timezone('US/Central')
            today = datetime.now(central_tz).strftime('%Y-%m-%d')
            
            if today not in data:
                data[today] = []
            
            # Check if we already have a tweet for this game today
            found = False
            for entry in data[today]:
                if entry.get('game_id') == str(game_id):
                    entry['tweet_id'] = str(tweet_id)
                    entry['posted_at'] = datetime.now(central_tz).isoformat()
                    found = True
                    break
            
            # Append if not found
            if not found:
                data[today].append({
                    'game_id': str(game_id),
                    'tweet_id': str(tweet_id),
                    'description': description,
                    'posted_at': datetime.now(central_tz).isoformat()
                })
            
            # Save back
            with open(self.posted_tweets_file, 'w') as f:
                json.dump(data, f, indent=2)
                
            print(f"💾 Saved Tweet ID {tweet_id} for {description}")
            
        except Exception as e:
            print(f"⚠️  Could not save Tweet ID: {e}")

    def _has_tweet_id_for_game(self, game_id: str) -> bool:
        """Return True if we have a recorded tweet_id for this game."""
        try:
            if not self.posted_tweets_file.exists():
                return False
            with open(self.posted_tweets_file, "r") as f:
                data = json.load(f) or {}
            gid = str(game_id)
            for _day, entries in (data.items() if isinstance(data, dict) else []):
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("game_id") == gid and entry.get("tweet_id"):
                        return True
            return False
        except Exception:
            return False

    def _has_discord_post_for_game(self, game_id: str) -> bool:
        """Return True if we have already posted this game's report to Discord."""
        try:
            if not self.posted_tweets_file.exists():
                return False
            with open(self.posted_tweets_file, "r") as f:
                data = json.load(f) or {}
            gid = str(game_id)
            for _day, entries in (data.items() if isinstance(data, dict) else []):
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("game_id") == gid and entry.get("discord_posted_at"):
                        return True
            return False
        except Exception:
            return False

    def save_discord_post(self, game_id: str, description: str) -> None:
        """Record that we posted this game's report to Discord (for dedupe)."""
        try:
            data = self._load_posted_tweets()
            if data is None:
                return

            central_tz = pytz.timezone("US/Central")
            today = datetime.now(central_tz).strftime("%Y-%m-%d")
            if today not in data:
                data[today] = []

            gid = str(game_id)
            now_iso = datetime.now(central_tz).isoformat()
            found = False
            for entry in data[today]:
                if isinstance(entry, dict) and entry.get("game_id") == gid:
                    entry["discord_posted_at"] = now_iso
                    # Keep description up to date if missing
                    if description and not entry.get("description"):
                        entry["description"] = description
                    found = True
                    break

            if not found:
                data[today].append(
                    {
                        "game_id": gid,
                        "description": description,
                        "discord_posted_at": now_iso,
                    }
                )

            with open(self.posted_tweets_file, "w") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            print(f"⚠️  Could not record Discord post: {e}")

    def _should_force_reprocess(self, game_date: str) -> bool:
        """
        Allow replaying recently completed games, even if processed_games.json says they were processed.
        Set FORCE_REPROCESS_DAYS=N (e.g. 2) to replay last N days (Central time date strings).
        """
        try:
            raw = os.environ.get("FORCE_REPROCESS_DAYS", "").strip()
            if not raw:
                return False
            days = int(raw)
            if days <= 0:
                return False

            central_tz = pytz.timezone("US/Central")
            today = datetime.now(central_tz).date()
            start = today - timedelta(days=days)
            # game_date is YYYY-MM-DD
            gd = datetime.strptime(game_date, "%Y-%m-%d").date()
            return start <= gd <= today
        except Exception:
            return False
    
    def load_team_stats(self):
        """Load current team stats"""
        if self.team_stats_file.exists():
            try:
                with open(self.team_stats_file, 'r') as f:
                    return json.load(f)
            except Exception as e:
                print(f"⚠️  Could not load team stats: {e}")
        
        # Initialize empty structure
        try:
            from season_utils import current_season_string
            s_tag = current_season_string()
            s_display = f"{s_tag[:4]}-{s_tag[4:]}"
        except Exception:
            s_display = "current"

        return {
            'season': s_display,
            'generated_at': datetime.utcnow().isoformat(),
            'total_games': 0,
            'teams': {}
        }
    
    def save_team_stats(self, stats):
        """Save team stats"""
        try:
            with open(self.team_stats_file, 'w') as f:
                json.dump(stats, f, indent=2)
        except Exception as e:
            print(f"⚠️  Could not save team stats: {e}")
    
    def update_team_stats_from_game(self, game_data):
        """Extract metrics from a completed game and update team stats"""
        try:
            # Get team info from boxscore
            boxscore = game_data.get('boxscore', {})
            away_team = boxscore.get('awayTeam', {})
            home_team = boxscore.get('homeTeam', {})
            
            away_abbrev = away_team.get('abbrev')
            home_abbrev = home_team.get('abbrev')
            
            if not away_abbrev or not home_abbrev:
                return
            
            # Extract metrics using the report generator
            away_xg, home_xg = self.report_generator._calculate_xg_from_plays(game_data)
            away_hdc, home_hdc = self.report_generator._calculate_hdc_from_plays(game_data)
            away_gs, home_gs = self.report_generator._calculate_game_scores(game_data)
            
            # Load current stats
            stats = self.load_team_stats()
            
            # Update stats for both teams
            for team_abbrev, xg, hdc, gs in [
                (away_abbrev, away_xg, away_hdc, away_gs),
                (home_abbrev, home_xg, home_hdc, home_gs)
            ]:
                if team_abbrev not in stats['teams']:
                    stats['teams'][team_abbrev] = {
                        'games_played': 0,
                        'xg_sum': 0.0,
                        'hdc_sum': 0.0,
                        'gs_sum': 0.0,
                        'xg_avg': 0.0,
                        'hdc_avg': 0.0,
                        'gs_avg': 0.0
                    }
                
                team_data = stats['teams'][team_abbrev]
                team_data['games_played'] += 1
                team_data['xg_sum'] += float(xg or 0.0)
                team_data['hdc_sum'] += float(hdc or 0.0)
                team_data['gs_sum'] += float(gs or 0.0)
                
                # Recalculate averages
                if team_data['games_played'] > 0:
                    team_data['xg_avg'] = team_data['xg_sum'] / team_data['games_played']
                    team_data['hdc_avg'] = team_data['hdc_sum'] / team_data['games_played']
                    team_data['gs_avg'] = team_data['gs_sum'] / team_data['games_played']
            
            # Update metadata
            stats['generated_at'] = datetime.utcnow().isoformat()
            stats['total_games'] = sum(team['games_played'] for team in stats['teams'].values())
            
            # Save updated stats
            self.save_team_stats(stats)
            print(f"✅ Updated team stats for {away_abbrev} vs {home_abbrev}")
            
        except Exception as e:
            print(f"⚠️  Error updating team stats: {e}")
    
    def get_todays_games(self):
        """Get all games from today and yesterday (based on Central Time)
        
        Checks both dates because:
        - Games can finish late at night (after midnight CT)
        - When running early morning (3-6 AM), we want yesterday's completed games
        - When running later, we want today's completed games
        """
        import pytz
        from datetime import timedelta
        
        # Use proper Central Time (handles DST automatically)
        central_tz = pytz.timezone('US/Central')
        central_now = datetime.now(central_tz)
        today = central_now.strftime('%Y-%m-%d')
        yesterday = (central_now - timedelta(days=1)).strftime('%Y-%m-%d')
        
        print(f"🕐 Current time (CT): {central_now.strftime('%Y-%m-%d %I:%M:%S %p')}")
        print(f"📅 Checking games from: {yesterday} and {today}")
        
        all_games = []
        games_by_date = {}  # Track which date each game belongs to
        
        # Check both yesterday and today to catch games that finished overnight
        dates_to_check = [yesterday, today]
        
        for check_date in dates_to_check:
            try:
                schedule = self.client.get_game_schedule(check_date)
                if schedule and 'gameWeek' in schedule:
                    for day in schedule['gameWeek']:
                        if day.get('date') == check_date and 'games' in day:
                            for game in day['games']:
                                all_games.append(game)
                                # Store the date for this game
                                games_by_date[str(game.get('id'))] = check_date
                            print(f"   Found {len(day['games'])} games on {check_date}")
            except Exception as e:
                print(f"❌ Error fetching schedule for {check_date}: {e}")
                import traceback
                traceback.print_exc()
        
        # Store games_by_date for later use
        self.games_by_date = games_by_date
        return all_games
    
    def generate_and_post_game(self, game_id, away_team, home_team):
        """Generate report and post to Twitter for a single game"""
        print(f"\n{'='*60}")
        print(f"🏒 PROCESSING: {away_team} @ {home_team}")
        print(f"{'='*60}")
        
        # Generate the report
        print(f"\n📊 Generating report for {away_team} @ {home_team}...")
        try:
            # Fetch comprehensive game data
            game_data = self.client.get_comprehensive_game_data(game_id)
            
            if not game_data:
                print(f"❌ Failed to fetch game data")
                return False
            
            # Update team stats from this completed game
            print(f"📈 Updating team stats from completed game...")
            self.update_team_stats_from_game(game_data)
            
            # Create output filename
            output_filename = f"/tmp/nhl_postgame_report_{away_team}_vs_{home_team}_{game_id}.pdf"
            
            # Import and run the PDF generator
            from pdf_report_generator import PostGameReportGenerator
            
            generator = PostGameReportGenerator()
            pdf_path = generator.generate_report(game_data, output_filename, game_id)

            # Ingest ALL postgame report metrics (append-only JSONL) for analysis
            try:
                try:
                    from utils.event_store import append_postgame_metrics_event
                except Exception:
                    from event_store import append_postgame_metrics_event

                payload = generator.collect_postgame_metrics(game_data, game_id=game_id)
                append_postgame_metrics_event(
                    {
                        "game_id": str(game_id),
                        "date": game_data.get("game_center", {}).get("gameDate") or payload.get("date"),
                        "away_team": payload.get("away_team") or away_team,
                        "home_team": payload.get("home_team") or home_team,
                        "postgame_metrics": payload.get("postgame", payload),
                    }
                )
                print("✅ Appended postgame metrics event")
            except Exception as e:
                print(f"⚠️  Could not append postgame metrics event: {e}")
            
            if not generator.is_high_fidelity:
                print(f"⚠️  Low-fidelity report detected for game {game_id} (Comparison failed).")
                print(f"   Suppressed social media posts per integrity standards.")
                # Mark as processed anyway so we don't keep trying failed archival games
                return True
            
            if not pdf_path or not Path(pdf_path).exists():
                print(f"❌ Report generation failed")
                return False
            
            print(f"✅ Report generated: {pdf_path}")
            
            # Learn from this game's data
            self.learn_from_game(game_data, game_id, away_team, home_team)
            
            # Update Advanced Goalie and Team Metrics
            print(f"🔄 Updating advanced goalie and team metrics for game {game_id}...")
            try:
                self.goalie_builder.process_game(game_data)
                self.goalie_builder.save()
                
                self.team_metrics_builder.process_game(game_data)
                self.team_metrics_builder.save()
                print("✅ Advanced metrics updated successfully")
            except Exception as e:
                print(f"⚠️ Failed to update advanced metrics: {e}")
            
            # Convert PDF to PNG using pdf2image
            from pdf2image import convert_from_path
            
            output_dir = Path("/tmp/nhl_images")
            output_dir.mkdir(exist_ok=True)
            
            # Convert PDF to PNG.
            # These reports are text-dense and get downscaled in the X timeline,
            # so we render at higher DPI to preserve small table text (especially sprite bars).
            pages = convert_from_path(pdf_path, dpi=400)
            
            if not pages:
                print(f"❌ PDF conversion failed - no pages")
                return False
            
            # Stitch all pages into a single tall image (fixes truncated reports)
            if len(pages) == 1:
                final_image = pages[0]
            else:
                from PIL import Image as PILImage
                total_width = max(p.width for p in pages)
                total_height = sum(p.height for p in pages)
                final_image = PILImage.new('RGB', (total_width, total_height), 'white')
                y_offset = 0
                for page in pages:
                    final_image.paste(page, (0, y_offset))
                    y_offset += page.height
                print(f"📐 Stitched {len(pages)} pages into single image ({total_width}x{total_height})")
                
                # Auto-crop the stitched image to remove empty space at the bottom (useful for OT spill-over)
                try:
                    gray = final_image.convert('L')
                    # Threshold: Paper.png pixels are very bright (> 220ish). Text/lines are darker.
                    # Convert content pixels (< 230) to 255 (white) and background to 0 (black).
                    content_mask = gray.point(lambda p: 255 if p < 230 else 0)
                    bbox = content_mask.getbbox()
                    
                    if bbox:
                        # getbbox returns (left, upper, right, lower)
                        # Add a padding of 150 pixels below the actual content
                        crop_bottom = min(bbox[3] + 150, final_image.height)
                        
                        # Only crop if there's a significant amount of empty space (e.g. > 200px)
                        if final_image.height - crop_bottom > 200:
                            final_image = final_image.crop((0, 0, final_image.width, crop_bottom))
                            print(f"✂️ Cropped image height from {total_height} to {crop_bottom} to remove empty space")
                except Exception as e:
                    print(f"⚠️ Could not auto-crop image: {e}")
            
            image_filename = f"nhl_postgame_report_{away_team}_vs_{home_team}_{game_id}.png"
            image_path = output_dir / image_filename
            final_image.save(image_path, 'PNG')
            
            if not image_path or not Path(image_path).exists():
                print(f"❌ Image conversion failed")
                # Clean up PDF
                try:
                    Path(pdf_path).unlink()
                except:
                    pass
                return False
            
            print(f"✅ Image converted: {image_path}")
            
            # Clean up PDF file (no longer needed)
            try:
                Path(pdf_path).unlink()
                print(f"🗑️  Cleaned up PDF: {pdf_path}")
            except Exception as e:
                print(f"⚠️  Could not delete PDF: {e}")
            
        except Exception as e:
            print(f"❌ Error generating report: {e}")
            import traceback
            traceback.print_exc()
            return False
        
        # Post to X (with strict duplicate protection)
        if self._has_tweet_id_for_game(str(game_id)):
            print(f"ℹ️  X already posted for game {game_id}; skipping X to avoid duplicates.")
            twitter_success = True
            tweet_id = None
        else:
            away_hashtag = TEAM_HASHTAGS.get(away_team, f'#{away_team}')
            home_hashtag = TEAM_HASHTAGS.get(home_team, f'#{home_team}')
            tweet_text = f"{away_hashtag} vs {home_hashtag}"
            twitter_success, tweet_id = self.post_to_x(
                tweet_text=tweet_text,
                image_path=image_path,
                game_id=game_id,
                description=f"{away_team} vs {home_team}",
            )
        
        # Post to Discord (also non-fatal)
        try:
            if os.environ.get("SKIP_DISCORD_POST", "false").lower() == "true":
                print("ℹ️  SKIP_DISCORD_POST=true; not posting to Discord.")
            # If X is failing and we keep retrying the game, avoid spamming Discord
            # with the same report image on every run.
            elif self._has_discord_post_for_game(str(game_id)):
                print("ℹ️  Discord already posted for this game_id; skipping Discord to avoid duplicates.")
            else:
                if self.post_to_discord(away_team, home_team, image_path):
                    self.save_discord_post(str(game_id), f"{away_team} vs {home_team}")
        except Exception as e:
            print(f"⚠️  Discord posting failed (non-fatal): {e}")
        
        # Clean up image file
        try:
            Path(image_path).unlink()
            print(f"🗑️  Cleaned up image: {image_path}")
        except Exception as e:
            print(f"⚠️  Could not delete image: {e}")
        
        # Default behavior: if Twitter post fails, do NOT mark as processed so the next run retries.
        require_twitter = os.environ.get("REQUIRE_TWITTER_POST", "true").lower() == "true"
        allow_twitter_failure = os.environ.get("ALLOW_TWITTER_FAILURE", "false").lower() == "true"

        if not twitter_success:
            if require_twitter and not allow_twitter_failure:
                print("❌ Twitter post did not succeed; game will NOT be marked processed so we can retry.")
                return False
            print("⚠️  Twitter post did not succeed; proceeding anyway (ALLOW_TWITTER_FAILURE=true).")

        # Trigger Goalie Cards posting for this completed game
        self.trigger_goalie_cards(game_id)

        return True

    def backfill_goalie_cards(self):
        """Post any recent final whose goalie card never made it to X."""
        try:
            for candidate in [
                Path(__file__).resolve().parent / "nhl-goalie-hub",
                Path(__file__).resolve().parent.parent / "nhl-goalie-hub",
                Path("nhl-goalie-hub"),
            ]:
                tool_script = candidate / "tools" / "auto_post_instat_goalie_cards.py"
                if tool_script.exists():
                    print(f"🛡️ Goalie card backfill via {candidate.name}...")
                    subprocess.run(
                        [sys.executable, str(tool_script), "--days", "4", "--max-posts", "12"],
                        cwd=str(candidate),
                        check=False,
                        timeout=900,
                    )
                    return
        except subprocess.TimeoutExpired:
            print("⚠️ Goalie card backfill timed out (900s); next pass will continue.")
        except Exception as e:
            print(f"⚠️ Goalie card backfill note: {e}")

    def trigger_goalie_cards(self, game_id):
        """Triggers goalie card generation and posting for this completed game."""
        try:
            for candidate in [
                Path(__file__).resolve().parent / "nhl-goalie-hub",
                Path(__file__).resolve().parent.parent / "nhl-goalie-hub",
                Path("nhl-goalie-hub")
            ]:
                tool_script = candidate / "tools" / "auto_post_instat_goalie_cards.py"
                if tool_script.exists():
                    print(f"🛡️ Triggering Goalie Cards for Game {game_id} via {candidate.name}...")
                    subprocess.run([sys.executable, str(tool_script), "--game", str(game_id)], cwd=str(candidate), check=False, timeout=600)
                    return
        except subprocess.TimeoutExpired:
            print(f"⚠️ Goalie card trigger timed out (180s) for game {game_id}")
        except Exception as e:
            print(f"⚠️ Goalie card trigger note: {e}")

        # If running in GitHub Actions and local hub script is not directly alongside:
        try:
            token = os.getenv("GOALIE_HUB_SYNC_TOKEN") or os.getenv("GH_PAT") or os.getenv("GITHUB_TOKEN")
            if token and os.getenv("GITHUB_ACTIONS") == "true":
                print(f"📡 Dispatching game-finished event to nhl-goalie-hub for Game {game_id}...")
                import urllib.request, json
                req = urllib.request.Request(
                    "https://api.github.com/repos/emilyfehr99/nhl-goalie-hub/dispatches",
                    data=json.dumps({"event_type": "game-finished", "client_payload": {"game_id": str(game_id)}}).encode("utf-8"),
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {token}",
                        "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "automated-post-game-reports"
                    }
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    print(f"✓ Goalie Hub dispatch status: {resp.status}")
        except Exception as e:
            print(f"⚠️ Remote goalie card dispatch note: {e}")
            
    def _x_cookie_credentials_configured(self) -> bool:
        return bool(os.getenv("X_AUTH_TOKEN", "").strip() and os.getenv("X_CT0", "").strip())

    def _prefer_x_cookie_posting(self) -> bool:
        mode = os.getenv("X_POST_MODE", "cookie").strip().lower()
        if mode == "api":
            return False
        if mode == "cookie":
            return True
        # auto: cookies when present, otherwise official API
        return self._x_cookie_credentials_configured()

    def post_to_x(self, tweet_text: str, image_path, game_id: str, description: str):
        """
        Post report image to X. Uses free cookie auth by default; falls back to official API.
        Returns (success: bool, tweet_id: str|None).
        """
        if self._has_tweet_id_for_game(str(game_id)):
            print(f"ℹ️  X already has recorded tweet for game {game_id}; skipping duplicate post.")
            return True, None

        print(f"\n🐦 Posting to X: {description}")
        use_cookies = self._prefer_x_cookie_posting()

        if use_cookies:
            if not self._x_cookie_credentials_configured():
                print("❌ X cookie posting enabled but X_AUTH_TOKEN / X_CT0 are not set.")
                print("   Add both as GitHub secrets (from x.com DevTools → Cookies).")
                return False, None
            try:
                print("   Mode: cookie session (no API credits)")
                poster = XCookiePoster()
                tweet_id = poster.post_with_media(tweet_text, Path(image_path))
                print(f"✅ Posted to X: {tweet_text}")
                print(f"   🔗 https://x.com/i/web/status/{tweet_id}")
                self.save_tweet_id(game_id, tweet_id, description)
                return True, tweet_id
            except Exception as e:
                msg = str(e)
                if "401" in msg or "403" in msg or "Authentication" in msg:
                    print("❌ X cookie auth failed — cookies may be expired.")
                    print("   Re-copy auth_token + ct0 from a logged-in x.com browser session.")
                elif "daily limit" in msg.lower() or "(344)" in msg or "(501)" in msg:
                    print("❌ X daily post limit reached — try again tomorrow.")
                else:
                    print(f"❌ X cookie posting failed: {e}")
                import traceback
                traceback.print_exc()

                if os.getenv("X_POST_MODE", "cookie").strip().lower() == "cookie":
                    print("   Continuing with Discord and cleanup...")
                    if any(t in msg for t in ("daily limit", "(344)", "(501)")):
                        raise
                    return False, None
                print("   Falling back to official X API...")

        # Official API fallback (requires paid credits)
        try:
            print("   Mode: official X API")
            poster = TwitterPoster()
            media_id = poster.upload_media(image_path)
            if not media_id:
                print("⚠️  Failed to upload image to X API")
                return False, None

            tweet = poster.client.create_tweet(text=tweet_text, media_ids=[media_id])
            tweet_id = tweet.data["id"]
            print(f"✅ Posted to X: {tweet_text}")
            print(f"   🔗 https://x.com/i/web/status/{tweet_id}")
            self.save_tweet_id(game_id, tweet_id, description)
            return True, tweet_id
        except Exception as e:
            msg = str(e)
            if "402" in msg or "Payment Required" in msg:
                print("❌ Official X API returned 402 Payment Required (no credits).")
                print("   Use cookie mode instead: set X_AUTH_TOKEN + X_CT0 secrets.")
            else:
                print(f"⚠️  Official X API posting failed: {e}")
            import traceback
            traceback.print_exc()
            print("   Continuing with Discord and cleanup...")
            return False, None

    def post_to_discord(self, away_team, home_team, image_path):
        """Post report to Discord"""
        try:
            print(f"\\n👾 Posting {away_team} @ {home_team} to Discord...")
            
            # Create message text
            message = f"**{away_team} vs {home_team}**\\nPost-Game Analysis Report 📊"
            
            # Send
            success = self.discord_poster.send_report(message, image_path)
            
            if success:
                print(f"✅ Posted to Discord: {away_team} vs {home_team}")
            else:
                print(f"⚠️  Failed to post to Discord")
                
            return success
        except Exception as e:
            print(f"❌ Error posting to Discord: {e}")
            return False
    
    def learn_from_game(self, game_data, game_id, away_team, home_team):
        """Learn from completed game data to improve predictions"""
        try:
            # Get win probability prediction from the report generator
            from pdf_report_generator import PostGameReportGenerator
            generator = PostGameReportGenerator()
            
            # Calculate win probability using current model
            win_prob = generator.calculate_win_probability(game_data)
            
            # Determine actual winner
            away_goals = game_data['boxscore']['awayTeam'].get('score', 0)
            home_goals = game_data['boxscore']['homeTeam'].get('score', 0)
            
            actual_winner = None
            if away_goals > home_goals:
                actual_winner = "away"
            elif home_goals > away_goals:
                actual_winner = "home"
            # If tied, we don't learn from it (shootout/OT games)
            
            if actual_winner:
                # Extract comprehensive metrics used in prediction
                metrics_used = {
                    "away_xg": 0.0, "home_xg": 0.0,
                    "away_hdc": 0, "home_hdc": 0,
                    "away_shots": game_data['boxscore']['awayTeam'].get('sog', 0),
                    "home_shots": game_data['boxscore']['homeTeam'].get('sog', 0),
                    "away_gs": 0.0, "home_gs": 0.0,
                    "away_goalie": None, "home_goalie": None,
                    "away_corsi_pct": 50.0, "home_corsi_pct": 50.0,
                    "away_power_play_pct": 0.0, "home_power_play_pct": 0.0,
                    "away_faceoff_pct": 50.0, "home_faceoff_pct": 50.0,
                    "away_hits": 0, "home_hits": 0,
                    "away_blocked_shots": 0, "home_blocked_shots": 0,
                    "away_giveaways": 0, "home_giveaways": 0,
                    "away_takeaways": 0, "home_takeaways": 0,
                    "away_penalty_minutes": 0, "home_penalty_minutes": 0
                }
                
                # Try to get comprehensive metrics if available
                try:
                    # Basic metrics
                    away_xg, home_xg = generator._calculate_xg_from_plays(game_data)
                    away_hdc, home_hdc = generator._calculate_hdc_from_plays(game_data)
                    away_gs, home_gs = generator._calculate_game_scores(game_data)
                    # Attempt to extract starting goalies from boxscore
                    try:
                        box = game_data.get('boxscore', {})

                        def extract_from_box(team_key):
                            team = box.get(team_key, {})
                            # 1) explicit goalie starters list if present
                            starters = team.get('goalies') or team.get('starters')
                            if starters and isinstance(starters, list):
                                for g in starters:
                                    nm = (g.get('name') or g.get('firstLastName') or g.get('playerName')) if isinstance(g, dict) else None
                                    if nm:
                                        return nm
                            # 2) fall back to players with G position
                            players = team.get('players') or []
                            if isinstance(players, dict):
                                players_iter = players.values()
                            else:
                                players_iter = players
                            goalie_candidates = []
                            for p in players_iter:
                                try:
                                    pos = p.get('positionCode') or p.get('position', {}).get('code')
                                    toi = p.get('toi') or p.get('timeOnIce') or 0
                                    starter = p.get('starter') or p.get('starting') or False
                                    name = p.get('name') or p.get('firstLastName') or p.get('playerName')
                                    if (pos == 'G' or pos == 'GOALIE') and name:
                                        # prefer flagged starter; otherwise highest TOI
                                        toi_int = 0
                                        try:
                                            s = str(toi)
                                            toi_int = int(s.replace(':','')[:4] or 0)
                                        except Exception:
                                            pass
                                        goalie_candidates.append((bool(starter), toi_int, name))
                                except Exception:
                                    continue
                            if not goalie_candidates:
                                return None
                            goalie_candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
                            return goalie_candidates[0][2]

                        metrics_used["away_goalie"] = extract_from_box('awayTeam')
                        metrics_used["home_goalie"] = extract_from_box('homeTeam')
                    except Exception:
                        pass
                    
                    # Advanced metrics from period stats
                    away_period_stats = generator._calculate_real_period_stats(game_data, game_data['boxscore']['awayTeam']['id'], 'away')
                    home_period_stats = generator._calculate_real_period_stats(game_data, game_data['boxscore']['homeTeam']['id'], 'home')
                    
                    metrics_used.update({
                        "away_xg": away_xg, "home_xg": home_xg,
                        "away_hdc": away_hdc, "home_hdc": home_hdc,
                        "away_gs": away_gs, "home_gs": home_gs,
                        "away_corsi_pct": np.mean(away_period_stats.get('corsi_pct', [50.0])),
                        "home_corsi_pct": np.mean(home_period_stats.get('corsi_pct', [50.0])),
                        "away_power_play_pct": np.mean(away_period_stats.get('pp_goals', [0])) / max(1, np.mean(away_period_stats.get('pp_attempts', [1]))) * 100,
                        "home_power_play_pct": np.mean(home_period_stats.get('pp_goals', [0])) / max(1, np.mean(home_period_stats.get('pp_attempts', [1]))) * 100,
                        "away_faceoff_pct": np.mean(away_period_stats.get('fo_pct', [50.0])),
                        "home_faceoff_pct": np.mean(home_period_stats.get('fo_pct', [50.0])),
                        "away_hits": np.mean(away_period_stats.get('hits', [0])),
                        "home_hits": np.mean(home_period_stats.get('hits', [0])),
                        "away_blocked_shots": np.mean(away_period_stats.get('bs', [0])),
                        "home_blocked_shots": np.mean(home_period_stats.get('bs', [0])),
                        "away_giveaways": np.mean(away_period_stats.get('gv', [0])),
                        "home_giveaways": np.mean(home_period_stats.get('gv', [0])),
                        "away_takeaways": np.mean(away_period_stats.get('tk', [0])),
                        "home_takeaways": np.mean(home_period_stats.get('tk', [0])),
                        "away_penalty_minutes": np.mean(away_period_stats.get('pim', [0])),
                        "home_penalty_minutes": np.mean(home_period_stats.get('pim', [0]))
                    })
                except Exception as e:
                    print(f"⚠️  Could not extract detailed metrics: {e}")
                
                # Add prediction to learning model
                # Use the actual game date, not today's date
                game_date = game_data.get('gameDate', datetime.now().strftime('%Y-%m-%d'))
                if isinstance(game_date, str):
                    # Convert from YYYY-MM-DD format
                    game_date = game_date.split('T')[0] if 'T' in game_date else game_date
                else:
                    game_date = datetime.now().strftime('%Y-%m-%d')
                
                # Enrich metrics_used with situational features for analysis
                try:
                    away_rest = self.learning_model._calculate_rest_days_advantage(away_team, 'away', game_date)
                    home_rest = self.learning_model._calculate_rest_days_advantage(home_team, 'home', game_date)
                except Exception:
                    away_rest = 0.0
                    home_rest = 0.0
                try:
                    away_goalie_perf = self.learning_model._goalie_performance_for_game(away_team, 'away', game_date)
                    home_goalie_perf = self.learning_model._goalie_performance_for_game(home_team, 'home', game_date)
                except Exception:
                    away_goalie_perf = 0.0
                    home_goalie_perf = 0.0
                try:
                    away_sos = self.learning_model._calculate_sos(away_team, 'away')
                    home_sos = self.learning_model._calculate_sos(home_team, 'home')
                except Exception:
                    away_sos = 0.0
                    home_sos = 0.0
                try:
                    away_venue_win_pct = self.learning_model._calculate_venue_win_percentage(away_team, 'away')
                    home_venue_win_pct = self.learning_model._calculate_venue_win_percentage(home_team, 'home')
                except Exception:
                    away_venue_win_pct = 0.5
                    home_venue_win_pct = 0.5
                metrics_used.update({
                    "away_rest": away_rest,
                    "home_rest": home_rest,
                    "away_goalie_perf": away_goalie_perf,
                    "home_goalie_perf": home_goalie_perf,
                    "away_sos": away_sos,
                    "home_sos": home_sos,
                    "away_venue_win_pct": away_venue_win_pct,
                    "home_venue_win_pct": home_venue_win_pct,
                })

                self.learning_model.add_prediction(
                    game_id=game_id,
                    date=game_date,
                    away_team=away_team,
                    home_team=home_team,
                    predicted_away_prob=win_prob['away_probability'],
                    predicted_home_prob=win_prob['home_probability'],
                    metrics_used=metrics_used,
                    actual_winner=actual_winner
                )
                # Online update correlation model
                try:
                    label = 'away' if actual_winner in (away_team, 'away') else 'home'
                    self.corr_model.online_update(metrics_used, label)
                except Exception:
                    pass
                
                print(f"🧠 Learned from {away_team} @ {home_team}: {actual_winner} won")
                print(f"   Prediction: {win_prob['away_probability']:.1f}% vs {win_prob['home_probability']:.1f}%")
                
        except Exception as e:
            print(f"⚠️  Error learning from game: {e}")
    
    def run(self):
        """Main execution for GitHub Actions"""
        print("="*60)
        print("🤖 NHL REPORT AUTOMATION - GITHUB ACTIONS")
        print("="*60)
        print(f"📅 Date: {datetime.now().strftime('%Y-%m-%d %I:%M:%S %p')}")
        print(f"📋 Previously processed: {len(self.processed_games)} games")
        print("="*60)
        
        # Get today's date context
        central_tz = pytz.timezone('US/Central')
        central_now = datetime.now(central_tz)
        today_str = central_now.strftime('%m-%d')
        
        # Define major holidays (Fixed dates + US Thanksgiving approximation if needed)
        # For simplicity, including New Year's, Christmas/Boxing Day, Veterans/Remembrance Day
        # US Thanksgiving is 4th Thursday in Nov.
        HOLIDAYS = {'01-01', '07-04', '11-11', '12-24', '12-25', '12-26', '12-31'}
        
        # Check for dynamic US Thanksgiving (4th Thursday in Nov)
        if central_now.month == 11 and central_now.weekday() == 3 and 22 <= central_now.day <= 28:
            HOLIDAYS.add(f"11-{central_now.day}")

        # Check for Memorial Day (Last Monday in May) - sometimes playoffs
        if central_now.month == 5 and central_now.weekday() == 0 and central_now.day >= 25:
             HOLIDAYS.add(f"05-{central_now.day}")

        # Check for Labor Day (First Monday in Sep)
        if central_now.month == 9 and central_now.weekday() == 0 and central_now.day <= 7:
             HOLIDAYS.add(f"09-{central_now.day}")
        
        is_weekend = central_now.weekday() >= 5 # 5=Sat, 6=Sun
        is_holiday = today_str in HOLIDAYS
        is_off_day = is_weekend or is_holiday
        
        current_hour = central_now.hour
        current_minute = central_now.minute
        
        # NOTE: Time-window skipping was originally intended to reduce unnecessary runs,
        # but the workflow cron already controls cadence. Skipping here can prevent
        # posting completed games (e.g. morning finals / late-night spillover).
        # Keep it optional behind an env flag.
        if os.environ.get("ENFORCE_TIME_WINDOW", "false").lower() == "true":
            should_skip = False
            skip_reason = ""

            if is_off_day:
                # Weekends & Holidays: Active 11:30 AM - 2:00 AM (next day)
                # Skip if: 02:00 <= Time < 11:30
                if 2 <= current_hour < 11:
                    should_skip = True
                elif current_hour == 11 and current_minute < 30:
                    should_skip = True

                if should_skip:
                    skip_reason = f"Weekend/Holiday Off-Hours ({current_hour}:{current_minute:02d} CT). Active: 11:30 AM - 2:00 AM."
            else:
                # Weekdays: Active 8:00 PM - 2:00 AM (next day)
                # Skip if: 02:00 <= Time < 20:00 (8 PM)
                if 2 <= current_hour < 20:
                    should_skip = True
                    skip_reason = f"Weekday Off-Hours ({current_hour}:{current_minute:02d} CT). Active: 8:00 PM - 2:00 AM."

            if should_skip:
                print(f"\n⏸️  Skipping run: {skip_reason}")
                return
        
        # Goalie cards are retried even when the team report was already posted.
        self.backfill_goalie_cards()

        # Get games from today
        games = self.get_todays_games()
        print(f"\n🔍 Found {len(games)} games from today")
        
        newly_completed = []
        
        # Get today's date to filter out old games
        central_tz = pytz.timezone('US/Central')
        central_now = datetime.now(central_tz)
        today = central_now.strftime('%Y-%m-%d')
        
        # Initialize games_by_date dict if not set
        if not hasattr(self, 'games_by_date'):
            self.games_by_date = {}
        
        # Check for completed games
        for game in games:
            game_id = str(game.get('id'))
            game_state = game.get('gameState', 'UNKNOWN')
            away_team = game.get('awayTeam', {}).get('abbrev', 'UNK')
            home_team = game.get('homeTeam', {}).get('abbrev', 'UNK')
            
            # Get game date from schedule (we stored this when fetching games)
            game_date = self.games_by_date.get(game_id, '')
            
            print(f"   {away_team} @ {home_team}: {game_state}" + (f" (Date: {game_date})" if game_date else ""))
            
            # Only process games that:
            # 1. Are completed (FINAL or OFF)
            # 2. Haven't been processed before
            # 3. Are from today
            # If game is already processed, skip it
            is_today = game_date == today
            is_already_processed = game_id in self.processed_games

            # If Twitter posting is required, "processed" should mean "we have a tweet id".
            # This avoids state drift where processed_games.json is ahead of actual posts.
            require_twitter = os.environ.get("REQUIRE_TWITTER_POST", "true").lower() == "true"
            allow_twitter_failure = os.environ.get("ALLOW_TWITTER_FAILURE", "false").lower() == "true"
            has_tweet = self._has_tweet_id_for_game(game_id)
            processed_but_missing_tweet = require_twitter and (not allow_twitter_failure) and is_already_processed and (not has_tweet)
            force_reprocess = self._should_force_reprocess(game_date)
            
            if is_already_processed:
                if processed_but_missing_tweet:
                    print("      🔁 Was processed but no tweet_id recorded; reprocessing.")
                    newly_completed.append({'id': game_id, 'away': away_team, 'home': home_team})
                elif force_reprocess:
                    print(f"      🔁 FORCE_REPROCESS_DAYS active; reprocessing (date={game_date}).")
                    newly_completed.append({'id': game_id, 'away': away_team, 'home': home_team})
                else:
                    print(f"      ⏭️  Already processed, skipping")
            elif game_state in ['FINAL', 'OFF']:
                print(f"      ✅ NEW COMPLETED GAME!")
                newly_completed.append({
                    'id': game_id,
                    'away': away_team,
                    'home': home_team
                })
        
        if not newly_completed:
            print(f"\n✅ No new completed games to process")
            return
        
        print(f"\n🚀 Processing {len(newly_completed)} new game(s)...")
        
        # Process each newly completed game
        success_count = 0
        for game_info in newly_completed:
            try:
                success = self.generate_and_post_game(
                    game_info['id'],
                    game_info['away'],
                    game_info['home']
                )

                # Also post to Discord (don't fail run if this fails)
                # Note: We need the image path for this, but generate_and_post_game cleans it up.
                # Refactoring note: Ideally generate_and_post_game should return the image path or accept a callback.
                # For now, let's modify generate_and_post_game to call Discord internally BEFORE cleanup.
                
                if success:
                    # Only mark as processed if successfully posted
                    self.processed_games.add(game_info['id'])
                    self.save_processed_games()  # Save after each success
                    success_count += 1
                    print(f"✅ COMPLETED: {game_info['away']} @ {game_info['home']}")
                else:
                    print(f"⚠️  FAILED: {game_info['away']} @ {game_info['home']} - will retry next run")
                    
            except Exception as e:
                print(f"❌ Error processing game: {e}")
                import traceback
                traceback.print_exc()
                print(f"⚠️  Game {game_info['id']} not marked as processed - will retry next run")
                continue
        
        # Save processed games
        self.save_processed_games()
        
        # Run daily model update
        print(f"\n{'='*60}")
        print("🧠 UPDATING MODEL...")
        print("="*60)
        try:
            model_perf = self.learning_model.run_daily_update()
            print(f"📊 Model Performance: {model_perf['accuracy']:.3f} accuracy ({model_perf['correct_predictions']}/{model_perf['total_games']} games)")
            print(f"📈 Recent Accuracy: {model_perf['recent_accuracy']:.3f}")
            
            # Periodic re-fitting of correlation weights (every ~25 games)
            if model_perf['total_games'] % 25 == 0:
                print("🔄 Re-fitting correlation model weights...")
                try:
                    self.corr_model.refit_weights_from_history()
                except Exception as e:
                    print(f"⚠️  Error re-fitting correlation weights: {e}")
        except Exception as e:
            print(f"⚠️  Error updating model: {e}")
        
        print(f"\n{'='*60}")
        print(f"🎉 Run Complete!")
        print(f"✅ Successfully posted: {success_count}/{len(newly_completed)}")
        print(f"📊 Total processed games: {len(self.processed_games)}")
        print("="*60)

    def get_playoff_games_missing_x_post(self, start_date: str, end_date: str | None = None):
        """Return chronological playoff games without a recorded tweet_id."""
        if end_date is None:
            central_tz = pytz.timezone("US/Central")
            end_date = datetime.now(central_tz).strftime("%Y-%m-%d")

        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
        missing = []

        current = start
        while current <= end:
            check_date = current.strftime("%Y-%m-%d")
            try:
                schedule = self.client.get_game_schedule(check_date)
                for day in schedule.get("gameWeek", []):
                    if day.get("date") != check_date:
                        continue
                    for game in day.get("games", []):
                        game_id = str(game.get("id", ""))
                        game_type = game.get("gameType")
                        is_playoff = (game_type == 3) or (len(game_id) == 10 and game_id[4:6] == "03")
                        if not is_playoff:
                            continue
                        if game.get("gameState") not in ["FINAL", "OFF"]:
                            continue
                        if self._has_tweet_id_for_game(game_id):
                            continue
                        away = game.get("awayTeam", {}).get("abbrev", "UNK")
                        home = game.get("homeTeam", {}).get("abbrev", "UNK")
                        missing.append(
                            {
                                "id": game_id,
                                "date": check_date,
                                "away": away,
                                "home": home,
                            }
                        )
            except Exception as e:
                print(f"⚠️  Could not load schedule for {check_date}: {e}")
            current += timedelta(days=1)

        missing.sort(key=lambda g: (g["date"], g["id"]))
        return missing

    def _is_x_daily_limit_error(self, exc: Exception) -> bool:
        msg = str(exc)
        return any(
            token in msg
            for token in (
                "daily limit",
                "(344)",
                "(501)",
                "reached your daily limit",
            )
        )

    def run_x_backfill(self):
        """Post all playoff reports that never made it to X."""
        default_start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        start_date = os.environ.get("BACKFILL_START_DATE", default_start).strip()
        delay_seconds = int(os.environ.get("X_POST_DELAY_SECONDS", "45"))

        games = self.get_playoff_games_missing_x_post(start_date)
        print(f"\n📋 X backfill: {len(games)} playoff game(s) missing tweets since {start_date}")

        if not games:
            print("✅ Nothing to backfill.")
            return

        success_count = 0
        hit_daily_limit = False
        for idx, game in enumerate(games, 1):
            print(f"\n{'='*60}")
            print(f"BACKFILL {idx}/{len(games)}: {game['away']} @ {game['home']} ({game['date']})")
            print(f"{'='*60}")
            try:
                if self.generate_and_post_game(game["id"], game["away"], game["home"]):
                    self.processed_games.add(game["id"])
                    self.save_processed_games()
                    success_count += 1
                    print(f"✅ Backfilled: {game['away']} @ {game['home']}")
                else:
                    print(f"⚠️  Backfill failed for {game['away']} @ {game['home']}")
            except Exception as e:
                print(f"❌ Backfill error for {game['id']}: {e}")
                import traceback
                traceback.print_exc()
                if self._is_x_daily_limit_error(e):
                    hit_daily_limit = True
                    print("🛑 X daily post limit reached — stopping backfill for today.")
                    break

            if idx < len(games) and delay_seconds > 0 and not hit_daily_limit:
                print(f"⏳ Waiting {delay_seconds}s before next X post...")
                import time
                time.sleep(delay_seconds)

        remaining = len(games) - success_count
        print(f"\n🎉 X backfill complete: {success_count}/{len(games)} posted")
        if hit_daily_limit or remaining > 0:
            print(f"⏸️  {remaining} game(s) still need posting — re-run tomorrow when X resets daily limits.")


    def commit_and_push_state(self, message="Update processed games and stats [skip ci]"):
        """Safely commit and push tracking files to git during live monitoring"""
        try:
            import time
            subprocess.run(["git", "config", "--local", "user.email", "github-actions[bot]@users.noreply.github.com"], check=False)
            subprocess.run(["git", "config", "--local", "user.name", "GitHub Actions Bot"], check=False)
            
            files_to_add = [
                "processed_games.json",
                "posted_tweets.json",
                "win_probability_predictions_v2.json",
                "data/goalie_stats.json",
                "data/team_advanced_metrics.json"
            ]
            for f in files_to_add:
                if Path(f).exists():
                    subprocess.run(["git", "add", "-f", f], check=False)
            
            for stats_file in list(Path('.').glob('season_*_team_stats.json')) + list(Path('data').glob('season_*_team_stats.json')):
                if stats_file.exists():
                    subprocess.run(["git", "add", "-f", str(stats_file)], check=False)
            
            for tracked in files_to_add:
                path = Path(tracked)
                if path.exists() and ("<<<<<<<" in path.read_text(errors="ignore") or ">>>>>>>" in path.read_text(errors="ignore")):
                    print(f"❌ {tracked} contains merge conflict markers; not committing it.")
                    subprocess.run(["git", "reset", "HEAD", "--", tracked], check=False)
                    return

            diff_res = subprocess.run(["git", "diff", "--staged", "--quiet"])
            if diff_res.returncode != 0:
                print(f"📝 Committing tracking updates: {message}")
                subprocess.run(["git", "commit", "-m", message], check=False)
                for attempt in range(1, 6):
                    push_res = subprocess.run(["git", "push", "origin", "HEAD:main"])
                    if push_res.returncode == 0:
                        print("✅ Successfully pushed state to GitHub")
                        break
                    print(f"⚠️ Push failed (attempt {attempt}). Rebasing and retrying...")
                    rebase_res = subprocess.run(["git", "pull", "--rebase", "-X", "theirs", "--autostash", "origin", "main"], check=False)
                    if rebase_res.returncode != 0:
                        subprocess.run(["git", "rebase", "--abort"], check=False)
                        print("❌ Rebase failed. Leaving posted_tweets.json untouched instead of merging conflict markers.")
                        return
                    time.sleep(2 * attempt)
        except Exception as e:
            print(f"⚠️ Warning during git commit/push: {e}")

    def run_live_monitor(self, max_duration_minutes=330, poll_interval=45):
        """
        Continuously monitor live games in GitHub Actions while games are active.
        Posts reports instantly upon game completion and pushes state to Git.
        Exits cleanly when no games are actively in progress to let scheduled triggers rotate.
        """
        import time
        central_tz = pytz.timezone("US/Central")
        start_time = time.time()
        max_duration_seconds = max_duration_minutes * 60

        print("=" * 60)
        print("🤖 NHL LIVE GAME MONITOR - GITHUB ACTIONS")
        print("=" * 60)
        print(f"📅 Start Time (CT): {datetime.now(central_tz).strftime('%Y-%m-%d %I:%M:%S %p')}")
        print(f"⏱️  Max runtime: {max_duration_minutes} minutes")
        print(f"⏱️  Active poll interval: {poll_interval} seconds")
        print(f"📋 Initial processed games: {len(self.processed_games)}")
        print("=" * 60)

        consecutive_idle_checks = 0

        while True:
            elapsed = time.time() - start_time
            if elapsed >= max_duration_seconds:
                print(f"\n⏰ Max monitoring duration of {max_duration_minutes}m reached. Session rotating cleanly.")
                break

            # Fetch all games across Central Time window (yesterday + today to handle midnight rollovers)
            games = self.get_todays_games()
            if not games:
                print("\n⏸️ No games found in current schedule window. Exiting cleanly.")
                break

            target_games = games
            total_target = len(target_games)
            completed_and_processed = 0
            live_count = 0
            future_count = 0
            newly_completed = []

            for game in target_games:
                game_id = str(game.get("id"))
                game_state = game.get("gameState", "UNKNOWN")
                away_team = game.get("awayTeam", {}).get("abbrev", "UNK")
                home_team = game.get("homeTeam", {}).get("abbrev", "UNK")
                game_date = self.games_by_date.get(game_id, "")

                is_already_processed = game_id in self.processed_games
                force_reprocess = self._should_force_reprocess(game_date)

                if is_already_processed and not force_reprocess:
                    completed_and_processed += 1
                elif game_state in ["FINAL", "OFF"]:
                    print(f"\n🚨 GAME FINISHED DETECTED: {away_team} @ {home_team} (ID: {game_id})")
                    newly_completed.append({
                        "id": game_id,
                        "away": away_team,
                        "home": home_team
                    })
                elif game_state in ["LIVE", "CRIT", "OVER"]:
                    live_count += 1
                elif game_state in ["PRE", "FUT"]:
                    future_count += 1
                else:
                    # Unrecognized state (e.g. intermission / delay) for an unprocessed game:
                    # treat as active to prevent premature monitor shutdown.
                    live_count += 1

            # Goalie cards retry here. The per-game trigger is one-shot and used to
            # drop the card when PBP lagged or the render timed out.
            self.backfill_goalie_cards()

            # Process newly completed games immediately
            if newly_completed:
                print(f"\n🚀 Processing {len(newly_completed)} newly completed game(s)...")
                for g_info in newly_completed:
                    try:
                        success = self.generate_and_post_game(g_info["id"], g_info["away"], g_info["home"])
                        if success:
                            self.processed_games.add(g_info["id"])
                            self.save_processed_games()
                            completed_and_processed += 1
                            print(f"✅ SUCCESSFULLY POSTED & PROCESSED: {g_info['away']} @ {g_info['home']}")
                            self.commit_and_push_state(f"Auto-post game report {g_info['away']} vs {g_info['home']} [skip ci]")
                        else:
                            print(f"⚠️ Failed to post {g_info['away']} @ {g_info['home']}; will retry on next check.")
                    except Exception as e:
                        print(f"❌ Error processing game {g_info['id']}: {e}")

            # If ALL games in the window are completed and processed, run daily model update and exit
            if total_target > 0 and completed_and_processed >= total_target and live_count == 0 and future_count == 0:
                print(f"\n🎉 ALL {total_target} games in current schedule window are COMPLETED and PROCESSED!")
                print("🧠 Running final daily model update...")
                try:
                    self.learning_model.run_daily_update()
                    self.commit_and_push_state("Daily model update and final game state [skip ci]")
                except Exception as e:
                    print(f"⚠️ Model update error: {e}")
                print("👋 Exiting cleanly.")
                break

            # If no games are actively on the ice (LIVE/CRIT/OVER), check if upcoming games start soon:
            effective_poll_interval = poll_interval
            if live_count == 0 and len(newly_completed) == 0:
                # Check if there are any unprocessed games that have already started in the last 5 hours
                unprocessed_started = []
                now_utc = datetime.now(pytz.utc)
                for g in target_games:
                    gid = str(g.get("id"))
                    if gid not in self.processed_games:
                        s_str = g.get("startTimeUTC")
                        if s_str:
                            try:
                                s_dt = datetime.fromisoformat(s_str.replace("Z", "+00:00"))
                                elapsed_sec = (now_utc - s_dt).total_seconds()
                                if 0 <= elapsed_sec <= 18000:
                                    unprocessed_started.append(gid)
                            except Exception:
                                pass

                if unprocessed_started:
                    # An active game started recently but is not yet processed (e.g. pending official score certification)
                    # Keep runner alive!
                    consecutive_idle_checks = 0
                    effective_poll_interval = 45
                else:
                    # Find earliest upcoming game start time
                    min_wait_seconds = None
                    for g in target_games:
                        g_state = g.get("gameState", "UNKNOWN")
                        if g_state in ["PRE", "FUT"]:
                            s_str = g.get("startTimeUTC")
                            if s_str:
                                try:
                                    s_dt = datetime.fromisoformat(s_str.replace("Z", "+00:00"))
                                    wait_sec = (s_dt - now_utc).total_seconds()
                                    if min_wait_seconds is None or wait_sec < min_wait_seconds:
                                        min_wait_seconds = wait_sec
                                except Exception:
                                    pass

                    # If an upcoming game starts within 45 minutes, keep the runner alive!
                    if min_wait_seconds is not None and min_wait_seconds <= 2700:
                        consecutive_idle_checks = 0
                        effective_poll_interval = 60
                    else:
                        consecutive_idle_checks += 1
                        if consecutive_idle_checks >= 4:
                            print(f"\nℹ️ No games currently LIVE and no games starting in <= 45m ({future_count} upcoming, {completed_and_processed} done). Exiting cleanly; next schedule run will resume.")
                            break
            else:
                consecutive_idle_checks = 0

            # Active polling sleep
            remaining_mins = int((max_duration_seconds - elapsed) / 60)
            print(f"[{datetime.now(central_tz).strftime('%I:%M:%S %p')}] Status: {completed_and_processed}/{total_target} games processed | {live_count} LIVE on ice | {future_count} upcoming. Next poll in {effective_poll_interval}s ({remaining_mins}m left in runner session)...")
            time.sleep(effective_poll_interval)


if __name__ == '__main__':
    runner = GitHubActionsRunner()
    if os.environ.get("BACKFILL_X_PLAYOFFS", "false").lower() == "true":
        runner.run_x_backfill()
    elif os.environ.get("LIVE_MONITOR_MODE", "true").lower() == "true":
        max_mins = int(os.environ.get("MAX_MONITOR_MINUTES", "330"))
        runner.run_live_monitor(max_duration_minutes=max_mins)
    else:
        runner.run()



