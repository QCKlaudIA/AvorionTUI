import pytest


from avoriontui import steam
from avoriontui.system import CommandResult

SAMPLE = '''Steam Console Client (c) Valve Corporation
-- type 'quit' to exit --
Loading Steam API...OK
"565060"
{
\t"common"
\t{
\t\t"name"\t\t"Avorion Dedicated Server"
\t}
\t"depots"
\t{
\t\t"branches"
\t\t{
\t\t\t"public"
\t\t\t{
\t\t\t\t"buildid"\t\t"17839201"
\t\t\t\t"timeupdated"\t\t"1760000000"
\t\t\t}
\t\t\t"beta"
\t\t\t{
\t\t\t\t"buildid"\t\t"17900000"
\t\t\t\t"timeupdated"\t\t"1760100000"
\t\t\t}
\t\t\t"secret"
\t\t\t{
\t\t\t\t"buildid"\t\t"1"
\t\t\t\t"pwdrequired"\t\t"1"
\t\t\t}
\t\t}
\t}
}
Steam>
'''


def test_parse_vdf_nested_and_escapes():
    doc = steam.parse_vdf('"a" { "b" "c\\"d" "e" { "f" "1" } }')
    assert doc == {"a": {"b": 'c"d', "e": {"f": "1"}}}


@pytest.mark.parametrize("bad", ["", "no quotes here", '"a" { "b" ', '"a" "b"', '"a" { "b" } '])
def test_parse_vdf_rejects_malformed(bad):
    with pytest.raises(ValueError):
        steam.parse_vdf(bad)


def test_latest_build_and_branches(monkeypatch):
    monkeypatch.setattr(steam, "run", lambda cmd, **kw: CommandResult(0, SAMPLE, ""))
    assert steam.latest_build("public").build_id == "17839201"
    assert steam.latest_build("beta").time_updated == 1760100000
    assert [b.branch for b in steam.list_branches()] == ["beta", "public"]   # secret branch skipped


def test_latest_build_errors(monkeypatch):
    monkeypatch.setattr(steam, "run", lambda cmd, **kw: CommandResult(0, "no app info", ""))
    with pytest.raises(steam.SteamError):
        steam.latest_build()
    with pytest.raises(steam.SteamError):
        steam.latest_build("nonsense")


def test_parse_workshop_id():
    assert steam.parse_workshop_id("1819452708") == "1819452708"
    assert steam.parse_workshop_id("https://steamcommunity.com/sharedfiles/filedetails/?id=1819452708") == "1819452708"
    assert steam.parse_workshop_id("https://steamcommunity.com/workshop/filedetails/?id=1819452708&searchtext=x") == "1819452708"
    for bad in ("", "abc", "12", "https://evil.example/sharedfiles/filedetails/?id=1819452708",
                "https://steamcommunity.com/sharedfiles/filedetails/?id=1&id=2", "1819452708; rm -rf /"):
        with pytest.raises(ValueError):
            steam.parse_workshop_id(bad)


def test_workshop_details_batches_and_skips_unknown(monkeypatch):
    seen = {}

    def fake(url, data=None):
        seen["data"] = data
        return {"response": {"publishedfiledetails": [
            {"publishedfileid": "1819452708", "result": 1, "title": "Cool Mod", "time_updated": 5,
             "file_size": "1234", "tags": [{"tag": "Mod"}], "banned": 0},
            {"publishedfileid": "1751636748", "result": 9},
        ]}}
    monkeypatch.setattr(steam, "_http_json", fake)
    items = steam.workshop_details(["1819452708", "https://steamcommunity.com/sharedfiles/filedetails/?id=1751636748"])
    assert seen["data"]["itemcount"] == "2" and seen["data"]["publishedfileids[1]"] == "1751636748"
    assert [i.workshop_id for i in items] == ["1819452708"]
    assert items[0].title == "Cool Mod" and items[0].file_size == 1234 and items[0].tags == ["Mod"]
    assert items[0].url.endswith("?id=1819452708")


def test_workshop_search_needs_key(monkeypatch):
    with pytest.raises(steam.SteamError):
        steam.workshop_search("x", "")
    urls = []
    monkeypatch.setattr(steam, "_http_json", lambda url, data=None: urls.append(url) or {"response": {}})
    assert steam.workshop_search("x y", "KEY123") == []
    assert "appid=445220" in urls[0] and "search_text=x+y" in urls[0]
