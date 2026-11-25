# Reads the files of a parsing target. DfvfsReader opens them through dfVFS using only
# file_entry.vfs_path_spec.
import json
from dataclasses import dataclass

from dfvfs.lib import definitions
from dfvfs.path import factory as path_spec_factory
from dfvfs.resolver import context, resolver


@dataclass
class Sample:
    data: bytes | None
    link: str | None
    is_file: bool
    is_link: bool
    modification_time: str | None = None   # as recorded by the source file system, read through dfVFS
    type_chain: tuple = ()                 # dfVFS type indicators from the file up to the OS layer


_TYPES = {
    'OS': definitions.TYPE_INDICATOR_OS,
    'ZIP': definitions.TYPE_INDICATOR_ZIP,
    'TAR': definitions.TYPE_INDICATOR_TAR,
    'CPIO': definitions.TYPE_INDICATOR_CPIO,
    'GZIP': definitions.TYPE_INDICATOR_GZIP,
    'RAW': definitions.TYPE_INDICATOR_RAW,
    'TSK_PARTITION': definitions.TYPE_INDICATOR_TSK_PARTITION,
    'TSK': definitions.TYPE_INDICATOR_TSK,
}


def path_spec_from_json(text):
    def build(d):
        kwargs = {k: v for k, v in d.items() if k not in ('type_indicator', 'parent')}
        if d.get('parent'):
            kwargs['parent'] = build(d['parent'])
        return path_spec_factory.Factory.NewPathSpec(_TYPES[d['type_indicator']], **kwargs)
    return build(json.loads(text))


def type_chain(text):
    chain, d = [], json.loads(text)
    while d:
        chain.append(d['type_indicator'])
        d = d.get('parent')
    return tuple(chain)


class DfvfsReader:
    def __init__(self):
        # dfVFS caches file systems by weak reference; holding them avoids re-opening nested containers
        # (a CPIO inside a deflated ZIP member) for every file.
        self._context = context.Context()
        self._file_systems = {}
        self._volumes = {}

    def volume(self, vfs_path_spec):
        """Returns (key, file object of the volume holding the entry, location, type indicator)."""
        spec = path_spec_from_json(vfs_path_spec)
        if spec.parent is None:
            raise OSError('entry has no parent volume')
        key = spec.parent.comparable
        if key not in self._volumes:
            self._volumes[key] = resolver.Resolver.OpenFileObject(spec.parent, resolver_context=self._context)
        return key, self._volumes[key], getattr(spec, 'location', None), spec.type_indicator

    def entry(self, vfs_path_spec):
        spec = path_spec_from_json(vfs_path_spec)
        key = spec.parent.comparable if spec.parent else spec.comparable
        fs = self._file_systems.get(key)
        if fs is None:
            fs = resolver.Resolver.OpenFileSystem(spec, resolver_context=self._context)
            self._file_systems[key] = fs
        return fs.GetFileEntryByPathSpec(spec)

    def is_file(self, vfs_path_spec):
        fe = self.entry(vfs_path_spec)
        return fe is not None and fe.IsFile()

    def open(self, vfs_path_spec):
        """Sequential reader for the whole file (dfVFS file object)."""
        return self.entry(vfs_path_spec).GetFileObject()

    def sample(self, vfs_path_spec, size):
        """size None reads the whole file, 0 reads nothing."""
        fe = self.entry(vfs_path_spec)
        if fe is None:
            raise OSError('file entry not found')
        data = None
        if fe.IsFile() and size != 0:
            # Some dfVFS file objects (CPIO) return nothing for read() without a size.
            want = fe.size if size is None else min(size, fe.size)
            f = fe.GetFileObject()
            f.seek(0)  # cached file objects keep the offset of earlier reads
            chunks, got = [], 0
            while got < want:
                b = f.read(min(want - got, 8 << 20))
                if not b:
                    break
                chunks.append(b)
                got += len(b)
            data = b''.join(chunks)
        mtime = fe.modification_time
        return Sample(data=data, link=fe.link if fe.IsLink() else None, is_file=fe.IsFile(), is_link=fe.IsLink(),
                      modification_time=mtime.CopyToDateTimeString() if mtime else None,
                      type_chain=type_chain(vfs_path_spec))


class EngineReader:
    """Reads entries registered by the engine's evidence intake (cerberus_engine.evidence).

    There file_entry.vfs_path_spec is the engine locator: content comes from the working copy at work_relative_path
    inside the restored workspace (restore_input), links from link_target, and entries read from a disk image keep
    their dfVFS path spec in metadata.path_spec.
    """

    def __init__(self, workspace):
        from pathlib import Path
        self.workspace = Path(workspace)
        self._context = context.Context()
        self._volumes = {}

    @staticmethod
    def _locator(vfs_path_spec):
        return json.loads(vfs_path_spec)

    def _path(self, loc):
        rel = loc.get('work_relative_path')
        return self.workspace / rel if rel else None

    def is_file(self, vfs_path_spec):
        loc = self._locator(vfs_path_spec)
        p = self._path(loc)
        return loc.get('link_target') is None and p is not None and p.is_file()

    def sample(self, vfs_path_spec, size):
        """size None reads the whole file, 0 reads nothing."""
        loc = self._locator(vfs_path_spec)
        link = loc.get('link_target')
        p = self._path(loc)
        is_file = link is None and p is not None and p.is_file()
        if link is None and not is_file and size != 0:
            raise FileNotFoundError(f'no working copy at {loc.get("work_relative_path")}')
        data = None
        if is_file and size != 0:
            with open(p, 'rb') as f:
                data = f.read() if size is None else f.read(size)
        spec = (loc.get('metadata') or {}).get('path_spec')
        chain = []
        while spec:
            chain.append(spec.get('type_indicator'))
            spec = spec.get('parent')
        return Sample(data=data, link=link, is_file=is_file, is_link=link is not None,
                      modification_time=loc.get('modified_at'), type_chain=tuple(chain) or ('ENGINE_WORKSPACE',))

    def volume(self, vfs_path_spec):
        """Returns (key, file object of the volume holding the entry, location, type indicator)."""
        from dfvfs.serializer.json_serializer import JsonPathSpecSerializer
        metadata = self._locator(vfs_path_spec).get('metadata') or {}
        spec = metadata.get('path_spec')
        if not spec or not spec.get('parent'):
            raise OSError('entry was not read from a file system volume')
        path_spec = JsonPathSpecSerializer.ReadSerialized(json.dumps(spec))
        key = path_spec.parent.comparable
        if key not in self._volumes:
            self._volumes[key] = resolver.Resolver.OpenFileObject(path_spec.parent, resolver_context=self._context)
        # A path spec that names the entry by identifier has no location; the engine keeps the path in the volume.
        location = getattr(path_spec, 'location', None) or metadata.get('internal_path')
        return key, self._volumes[key], location, path_spec.type_indicator
