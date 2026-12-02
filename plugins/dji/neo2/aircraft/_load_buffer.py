"""Transaction-local, bounded batching without weakening row conflict checks."""
from collections import OrderedDict


class LoadBuffer:
    def __init__(self, connection, *, max_rows=512, max_bytes=4*1024*1024,
                 cache_entries=1024, cache_bytes=8*1024*1024):
        self.connection = connection
        self.max_rows, self.max_bytes = max_rows, max_bytes
        self.cache_entries, self.cache_bytes = cache_entries, cache_bytes
        self.columns = {}
        self.statements = OrderedDict()
        self.pending = {}
        self.tables = {}
        self.pending_bytes = 0
        self.bases = OrderedDict()
        self.basis_bytes = 0

    @staticmethod
    def _size(row):
        # Bound retained payload as well as the number of rows. A single large
        # row is immediately flushed rather than retained with other rows.
        return sum(len(value.encode('utf-8')) if isinstance(value, str)
                   else len(value) if isinstance(value, bytes) else 32
                   for value in row.values()) + 128*len(row)

    def _sql(self, table, columns, keys):
        signature = table, columns, keys
        if signature not in self.statements:
            fields = ','.join(columns)
            where = ' AND '.join(f'{key}=?' for key in keys)
            self.statements[signature] = (
                f'SELECT {fields} FROM {table} WHERE {where}',
                f'INSERT INTO {table} ({fields}) VALUES ({",".join("?" for _ in columns)})')
            if len(self.statements) > 256:
                self.statements.popitem(last=False)
        else:
            self.statements.move_to_end(signature)
        return self.statements[signature]

    def add(self, table, row, keys, conflict):
        if table not in self.columns:
            self.columns[table] = frozenset(item[1] for item in
                self.connection.execute(f'PRAGMA table_info({table})'))
        if set(row) - self.columns[table]:
            raise ValueError(f'unsupported COMMON DB columns for {table}: {set(row)-self.columns[table]}')
        columns, expected = tuple(row), tuple(row.values())
        key = table, tuple(row[name] for name in keys)
        cached = self.bases.get(key) if table == 'value_basis' else None
        pending = self.pending.get(key)
        if cached is not None:
            self.bases.move_to_end(key)
            prior = tuple(cached[0].get(name) for name in columns)
        elif pending is not None:
            prior = tuple(pending.get(name) for name in columns)
        else:
            select, _ = self._sql(table, columns, keys)
            prior = self.connection.execute(select, key[1]).fetchone()
        if prior is not None:
            if prior != expected:
                raise ValueError(conflict)
        else:
            size = self._size(row)
            if self.pending and (len(self.pending) >= self.max_rows
                                 or self.pending_bytes + size > self.max_bytes):
                self.flush()
            self.pending[key] = row
            self.tables.setdefault(table, []).append((columns, expected, keys))
            self.pending_bytes += size
            if size > self.max_bytes:
                self.flush()
        if table == 'value_basis' and cached is None:
            size = self._size(row)
            if size <= self.cache_bytes:
                self.bases[key] = (dict(row), size)
                self.basis_bytes += size
                while len(self.bases) > self.cache_entries or self.basis_bytes > self.cache_bytes:
                    _, (_, removed) = self.bases.popitem(last=False)
                    self.basis_bytes -= removed

    def flush(self):
        # Canonical semantic guards are immediate triggers, even with deferred
        # foreign keys. Every basis must exist before dependent result rows.
        ordered = sorted(self.tables, key=lambda table: table != 'value_basis')
        for table in ordered:
            rows = self.tables[table]
            # Keep each table's original insertion order, including automatic
            # integer IDs. Only consecutive equal column shapes are grouped.
            start = 0
            while start < len(rows):
                columns, _, keys = rows[start]
                end = start + 1
                while end < len(rows) and rows[end][0] == columns:
                    end += 1
                _, insert = self._sql(table, columns, keys)
                self.connection.executemany(insert, (rows[i][1] for i in range(start, end)))
                start = end
        self.pending.clear()
        self.tables.clear()
        self.pending_bytes = 0
