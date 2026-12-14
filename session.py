import configparser
import re
from io import StringIO
from pathlib import Path
from typing import Annotated, Literal
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core import CONTENT, DATA, Problem, safe_id, track_layouts, valid_car

WEATHER = {
    "clear": ("Clear", "3_clear"), "few": ("Few clouds", "4_mid_clear"),
    "scattered": ("Scattered clouds", "5_light_clouds"), "overcast": ("Overcast", "7_heavy_clouds"),
    "fog": ("Fog", "2_light_fog"),
}
WEATHER_PROFILE = DATA / "weather-profiles"
CM_WEATHER_KEY = re.compile(r"__CM_WFX_[A-Z_0-9]+")
GRAPHICS = re.compile(r"[A-Za-z0-9_ .+=-]{1,180}")


class Session(BaseModel):
    model_config = ConfigDict(extra="forbid")
    track: str
    layout: str = ""
    cars: list[str] = Field(min_length=1, max_length=12)
    car_slots: dict[str, Annotated[int, Field(ge=1, le=24, strict=True)]] | None = None
    drivers: int = Field(default=3, ge=1, le=24, strict=True)
    mode: Literal["practice", "race"] = "practice"
    practice: int = Field(default=180, ge=0, le=180, strict=True)
    qualifying: int = Field(default=8, ge=0, le=120, strict=True)
    laps: int = Field(default=5, ge=1, le=100, strict=True)
    grid_wait: int = Field(default=45, ge=10, le=180, strict=True)
    engine: Literal["base", "sol"] = "base"
    weather: str = "clear"
    clock: str = Field(default="17:15", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    time_rate: int = Field(default=1, ge=0, le=12, strict=True)
    air: int = Field(default=24, ge=5, le=55, strict=True)
    road: int = Field(default=31, ge=5, le=75, strict=True)
    wind: int = Field(default=5, ge=0, le=50, strict=True)
    grip: int = Field(default=100, ge=80, le=100, strict=True)
    abs: int = Field(default=1, ge=0, le=2, strict=True)
    tc: int = Field(default=1, ge=0, le=2, strict=True)
    stability: bool = False
    clutch: bool = True
    blankets: bool = True
    damage: int = Field(default=50, ge=0, le=100, strict=True)
    fuel: int = Field(default=100, ge=0, le=200, strict=True)
    wear: int = Field(default=100, ge=0, le=200, strict=True)

    @model_validator(mode="before")
    @classmethod
    def legacy_defaults(cls, value):
        if isinstance(value, dict) and "practice" not in value and (
            value.get("car_slots") is None or value.get("mode") == "race"
        ):
            return {**value, "practice": 30}
        return value

    @field_validator("track", "weather")
    @classmethod
    def safe_name(cls, value):
        return safe_id(value)

    @field_validator("layout")
    @classmethod
    def safe_layout(cls, value):
        return safe_id(value) if value else ""

    @field_validator("cars")
    @classmethod
    def safe_cars(cls, values):
        for value in values:
            safe_id(value)
        if len(values) != len(set(values)):
            raise ValueError("Select each car model once.")
        return values

    @model_validator(mode="after")
    def check_settings(self):
        if self.car_slots is not None:
            if set(self.car_slots) != set(self.cars):
                raise ValueError("Provide a slot count for exactly the selected car models.")
            total = sum(self.car_slots.values())
            if total > 24:
                raise ValueError("Use at most 24 slots in total.")
            if "drivers" in self.model_fields_set and self.drivers != total:
                raise ValueError("Driver slots must match the per-car slot total.")
            self.drivers = total
        if self.drivers < len(self.cars):
            raise ValueError("Set at least one slot for each car model.")
        if self.car_slots is None:
            self.car_slots = {
                car: self.drivers // len(self.cars) + int(index < self.drivers % len(self.cars))
                for index, car in enumerate(self.cars)
            }
        if self.mode == "practice" and self.practice == 0:
            raise ValueError("Practice needs a duration.")
        if self.engine == "base" and not "08:00" <= self.clock <= "18:00":
            raise ValueError("Base-game time must be between 08:00 and 18:00.")
        return self


class SkipRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def game_json(path):
    import json
    from http.client import HTTPException

    # Only fixed, local query paths are accepted.
    if path != "/INFO":
        raise ValueError("Unknown lobby endpoint.")
    try:
        opener = build_opener(ProxyHandler({}), SkipRedirects())
        with opener.open("http://127.0.0.1:8081" + path, timeout=1.4) as response:
            body = response.read(32_769)
        if len(body) > 32_768:
            return None
        data = json.loads(body)
        return data if isinstance(data, dict) else None
    except (OSError, HTTPException, ValueError):
        return None


def parser():
    configuration = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=False)
    configuration.optionxform = str.upper
    return configuration


def weather_profiles():
    return [{"id": path.stem, "name": path.stem.replace("-", " ").replace("_", " ").title()}
            for path in sorted(WEATHER_PROFILE.glob("*.ini")) if not path.is_symlink() and re.fullmatch(r"[\w-]+", path.stem)]


def validate_content(selection):
    track = CONTENT / "tracks" / selection.track
    reference = dict(track_layouts(track))
    if track.is_symlink() or selection.layout not in reference:
        raise Problem("This track layout is unavailable on the Dell.")
    try:
        capacity = int(reference[selection.layout].get("pitboxes", 0))
    except (TypeError, ValueError):
        capacity = 0
    if capacity > 0 and selection.drivers > capacity:
        raise Problem(f"This layout has {capacity} pits.")
    for car in selection.cars:
        folder = CONTENT / "cars" / car
        if folder.is_symlink() or not valid_car(folder):
            raise Problem(f"{car} is unavailable on the Dell.")


def read_weather_profile(path):
    if path.is_symlink() or path.stat().st_size > 128_000:
        raise Problem("Invalid weather profile.")
    profile = parser()
    profile.read_string(path.read_text(encoding="utf-8-sig"))
    graphics = profile.get("WEATHER_0", "GRAPHICS", fallback="")
    if not GRAPHICS.fullmatch(graphics):
        raise Problem("Profile is missing a valid WeatherFX GRAPHICS value.")
    options = {}
    for source in ("SERVER", "WEATHER_0"):
        options[source] = {
            k: v for k, v in (profile.items(source) if profile.has_section(source) else [])
            if CM_WEATHER_KEY.fullmatch(k) and GRAPHICS.fullmatch(v)
        }
    return graphics, options


def to_bytes(configuration):
    stream = StringIO()
    configuration.write(stream, space_around_delimiters=False)
    return stream.getvalue().encode()


def render_configs(selection, previous):
    validate_content(selection)
    config = parser()
    config.read_string(previous.decode("utf-8-sig", errors="replace"))
    if not config.has_section("SERVER"):
        raise Problem("The existing Kunos config needs a SERVER section.")
    general = config["SERVER"]
    for key in list(general):
        if CM_WEATHER_KEY.fullmatch(key):
            del general[key]
    hour, minute = map(int, selection.clock.split(":"))
    sun = round(16 * (hour + minute / 60 - 13))
    fields = {
        "TRACK": selection.track, "CONFIG_TRACK": selection.layout, "CARS": ";".join(selection.cars),
        "MAX_CLIENTS": selection.drivers, "SUN_ANGLE": sun, "TIME_OF_DAY_MULT": selection.time_rate,
        "PICKUP_MODE_ENABLED": 1, "REGISTER_TO_LOBBY": 0, "LOOP_MODE": 1,
        "TCP_PORT": 9600, "UDP_PORT": 9600, "HTTP_PORT": 8081,
        "ABS_ALLOWED": selection.abs, "TC_ALLOWED": selection.tc, "STABILITY_ALLOWED": int(selection.stability),
        "AUTOCLUTCH_ALLOWED": int(selection.clutch), "TYRE_BLANKETS_ALLOWED": int(selection.blankets),
        "DAMAGE_MULTIPLIER": selection.damage, "FUEL_RATE": selection.fuel, "TYRE_WEAR_RATE": selection.wear,
        "LEGAL_TYRES": "",
    }
    general.update({key: str(value) for key, value in fields.items()})
    for section in config.sections():
        if section in ("BOOK", "PRACTICE", "QUALIFY", "RACE", "DYNAMIC_TRACK") or section.startswith("WEATHER_"):
            config.remove_section(section)
    if selection.practice:
        config["PRACTICE"] = {"NAME": "Practice", "TIME": str(selection.practice), "IS_OPEN": "1"}
    if selection.mode == "race":
        if selection.qualifying:
            config["QUALIFY"] = {"NAME": "Qualifying", "TIME": str(selection.qualifying), "IS_OPEN": "1"}
        config["RACE"] = {"NAME": "Race", "LAPS": str(selection.laps), "WAIT_TIME": str(selection.grid_wait), "IS_OPEN": "1"}

    options = {}
    if selection.engine == "sol":
        try:
            graphics, options = read_weather_profile(WEATHER_PROFILE / f"{selection.weather}.ini")
        except (OSError, configparser.Error) as exc:
            raise Problem("Install the Content Manager weather profile before selecting it.") from exc
        general.update(options["SERVER"])
        if "__CM_WFX_TIME_MULT" in general:
            general["__CM_WFX_TIME_MULT"] = str(selection.time_rate)
    else:
        if selection.weather not in WEATHER:
            raise Problem("Unknown base-game weather.")
        graphics = WEATHER[selection.weather][1]

    config["WEATHER_0"] = {
        **options.get("WEATHER_0", {}),
        "GRAPHICS": graphics, "BASE_TEMPERATURE_AMBIENT": str(selection.air),
        "BASE_TEMPERATURE_ROAD": str(selection.road - selection.air),
        "VARIATION_AMBIENT": "0", "VARIATION_ROAD": "0",
        "WIND_BASE_SPEED_MIN": str(selection.wind), "WIND_BASE_SPEED_MAX": str(selection.wind),
        "WIND_BASE_DIRECTION": "0", "WIND_VARIATION_DIRECTION": "0",
    }
    config["DYNAMIC_TRACK"] = {
        "SESSION_START": str(selection.grip), "RANDOMNESS": "0", "SESSION_TRANSFER": "100", "LAP_GAIN": "0",
    }
    entry = parser()
    remaining = dict(selection.car_slots)
    models = []
    while len(models) < selection.drivers:
        for model in selection.cars:
            if remaining[model]:
                models.append(model)
                remaining[model] -= 1
    for index, model in enumerate(models):
        skins = sorted(p.name for p in (CONTENT / "cars" / model / "skins").glob("*")
                       if p.is_dir() and not p.is_symlink() and re.fullmatch(r"[a-zA-Z0-9_-]+", p.name))
        entry[f"CAR_{index}"] = {
            "MODEL": model, "SKIN": skins[index % len(skins)] if skins else "0",
            "SPECTATOR_MODE": "0", "DRIVERNAME": "", "TEAM": "", "GUID": "",
            "BALLAST": "0", "RESTRICTOR": "0",
        }
    return to_bytes(config), to_bytes(entry)
