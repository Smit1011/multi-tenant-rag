from fastapi import FastAPI

app = FastAPI(
    title="Multi-Tenant RAG API",
    description="Backend API for a permission-aware multi-tenant RAG system",
    version="0.1.0",
)


@app.get("/")
async def root():
    return {"message": "Multi-Tenant RAG API is running"}


@app.get("/health")
async def health():
    return {"status": "healthy"}