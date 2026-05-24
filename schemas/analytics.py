from pydantic import BaseModel


class AnalyticsResponse(BaseModel):
    data: dict

