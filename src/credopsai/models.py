"""The three inputs, as the model understood them and as the user confirmed them."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

Access = Literal["read_only", "read_write"]
USERNAME_RULE = (
    "3-32 characters: lowercase letters, digits and underscores, starting with a letter, "
    "and not starting with pg_, mysql, rds or credopsai"
)


def _not_reserved(name: str) -> str:
    if name.startswith(("pg_", "mysql", "rds", "credopsai")):
        raise ValueError("reserved username")
    return name


Username = Annotated[
    str, Field(pattern=r"^[a-z][a-z0-9_]{2,31}$", description=USERNAME_RULE), AfterValidator(_not_reserved)
]


class Intent(BaseModel):
    """What the model understood. Untrusted: it only ever becomes a proposal."""

    ready: bool = Field(description="True only when database, username and access are all known")
    database: str | None = Field(description="Exact database name from the permitted list")
    username: str | None = Field(description="Username to create, exactly as the user typed it")
    access: Access | None = Field(description="read_only or read_write, as the user asked")
    reply: str = Field(description="A question for whatever is missing, or a one-line summary")


class GrantRequest(BaseModel):
    """What the user confirmed: these three inputs, and nothing else."""

    model_config = ConfigDict(extra="forbid")

    database: str = Field(min_length=1, max_length=100, description="Registered database name")
    username: Username
    access: Access = Field(description="read_only or read_write")
