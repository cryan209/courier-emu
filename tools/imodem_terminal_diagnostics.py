"""Bounded post-window I-modem AT queries; require a complete return CONNECT.

The initial guard preserves the pair probe's existing 20M-instruction wait.
Subsequent deadlines use its 100-ms traffic clock, not LAPM timer settings.
"""
import re


class ImodemTerminalDiagnostics:
    def __init__(self, instructions, frame, commands=('ATI6',), *,
                 guard_instructions=20_000_000, timeout_frames=50):
        if guard_instructions < 0 or timeout_frames < 1 or not commands:
            raise ValueError('invalid terminal diagnostic limits or commands')
        self.stage, self.error = 'guard', None
        self.start_instructions, self.start_frame = instructions, frame
        self.guard_until = instructions + guard_instructions
        self.timeout_frames = timeout_frames
        self.deadline = None
        self.queries = list(commands)
        self.text, self.cursor = '', 0
        self.commands = []

    @property
    def done(self):
        return self.stage in ('done', 'failed')

    def poll(self, instructions, frame, incoming=''):
        if self.done:
            return None
        remaining = 16384 - len(self.text)
        self.text += incoming[:remaining]
        if len(incoming) > remaining:
            self.stage, self.error = 'failed', 'diagnostic output exceeded capture bound'
            return None
        response = self.text[self.cursor:]
        command = None
        if self.stage != 'guard' and ('\r\nERROR\r\n' in response or '\r\nNO CARRIER\r\n' in response):
            self.stage, self.error = 'failed', 'modem rejected diagnostic command or lost carrier'
        elif self.stage == 'guard' and instructions >= self.guard_until:
            command, self.stage = '+++', 'escaping'
        elif self.stage in ('escaping', 'querying') and '\r\nOK\r\n' in response:
            if self.queries:
                command, self.stage = self.queries.pop(0) + '\r', 'querying'
            else:
                command, self.stage = 'ATO\r', 'returning'
        elif self.stage == 'returning' and re.search(r'(?:^|[\r\n])CONNECT[^\r\n]*\r\n', response):
            self.stage = 'done'
        elif self.stage != 'guard' and frame >= self.deadline:
            self.stage, self.error = 'failed', f'timeout while {self.stage}'
        if command is not None:
            self.commands.append(dict(instructions=instructions, frame=frame, text=command))
            self.cursor = len(self.text)
            self.deadline = frame + self.timeout_frames
        return command

    def status(self):
        return dict(stage=self.stage, error=self.error, start_frame=self.start_frame,
                    start_instructions=self.start_instructions, commands=list(self.commands),
                    remaining_queries=len(self.queries), text=self.text)
