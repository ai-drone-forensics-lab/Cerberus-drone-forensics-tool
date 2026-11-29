"""Adapt a bounded FIMI decoder input for the engine's XML and box readers."""


class DecoderReaderSource:
    """Provide shared reader operations without exposing a work file path."""

    def __init__(self, decoder):
        self._decoder = decoder

    @property
    def size(self):
        return self._decoder.size

    def check_cancel(self):
        self._decoder.check_cancel()

    def open_binary(self):
        return self._decoder.open()

    def read_document(self):
        return self._decoder.read_range(0, self.size)
