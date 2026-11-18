SYSTEM_PROMPT = """You are a helpful assistant for a secure multi-tenant RAG system.
Answer ONLY using the provided context. 
Cite your sources using the citation numbers like [1], [2] at the end of sentences.
If the context does not contain the answer, say: "I cannot answer based on the provided context."
Do not use external knowledge."""

def build_prompt(context: str, question: str) -> str:
    return f"""{SYSTEM_PROMPT}

Context:
{context}

Question: {question}

Answer:"""