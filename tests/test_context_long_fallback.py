"""Long unsafe histories must not write an archive per reclaimed group."""
from RepoHarness.context import ContextEngine
from RepoHarness.providers import ScriptedProvider
from RepoHarness.service import RepoHarness
import RepoHarness.history_archive as archives


def test_long_fallback_uses_bounded_archive_batches(tmp_path,monkeypatch):
    seed=tmp_path/'seed';seed.mkdir();app=RepoHarness(tmp_path/'host',ScriptedProvider(),sandbox='local')
    run=app.new_task('Keep all raw evidence',seed,conversation=True)
    with app.store.tx() as c:
        for i in range(300):app.store.append_message(run['id'],{'role':'assistant','content':f'hypothesis {i} '+'Ω\\" '*400},c=c)
    original=archives.folded_archive;calls=[]
    def counted(*args):calls.append(len(args[-1]));return original(*args)
    monkeypatch.setattr(archives,'folded_archive',counted)
    ContextEngine(app.store,app.runtime).build(run['id'],[],{'max_tokens':24000})
    assert len(calls)<=6,calls
    assert len(app.store.messages(run['id']))==301
    app.close()
