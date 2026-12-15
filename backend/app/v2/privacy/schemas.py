from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class ConsentInput(Input):
    version: str = Field(min_length=1, max_length=40)
    accepted: StrictBool
    guardian: StrictBool = False

    @model_validator(mode='after')
    def affirmative_only(self):
        if self.accepted is not True:
            raise ValueError('Use the revoke endpoint to withdraw consent')
        return self


class RequestInput(Input):
    kind: Literal['account_deletion', 'child_deletion', 'feedback']
    family_id: int | None = Field(default=None, ge=1, le=9223372036854775807)
    child_id: int | None = Field(default=None, ge=1, le=9223372036854775807)
    reason: str = Field(default='', max_length=2000)
    client_id: str = Field(min_length=1, max_length=128)

    @model_validator(mode='after')
    def valid_scope(self):
        if self.kind == 'child_deletion' and (self.family_id is None or self.child_id is None):
            raise ValueError('Child deletion requires family_id and child_id')
        if self.kind == 'account_deletion' and (self.family_id is not None or self.child_id is not None):
            raise ValueError('Account deletion is scoped to the authenticated account')
        if self.kind == 'feedback' and (not self.reason or (self.child_id is not None and self.family_id is None)):
            raise ValueError('Feedback requires a reason and a valid optional scope')
        return self
