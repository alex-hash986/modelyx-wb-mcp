from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PositiveInt

Article = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,9}$")]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Search(Strict):
    query: str = Field(min_length=1, max_length=150, pattern=r"\S")
    limit: int = Field(default=10, ge=1, le=50)


class Product(Strict):
    article: Article
    available: bool | None = None
    name: str | None = None
    brand: str | None = None
    seller_id: PositiveInt | None = None
    seller: str | None = None
    price_kopecks: PositiveInt | None = None
    rating: float | None = Field(default=None, ge=0, le=5)
    feedbacks: int | None = Field(default=None, ge=0)


class Review(Strict):
    id: str
    text: str | None
    pros: str | None
    cons: str | None


class Summary(Strict):
    status: Literal["ok", "partial", "error"]
    message: str
    collected_at: AwareDatetime
    dest: int
    currency: Literal["RUB"] = "RUB"
    requested: int = Field(ge=1, le=50)
    products: list[Product]
    sources: dict[str, str]
    warnings: list[str]

    @property
    def coverage(self):
        return len(self.products) / self.requested


class Result(Summary):
    reviews: list[Review] | None = None
