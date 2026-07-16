import os
import chromadb
from pypdf import PdfReader
import google.generativeai as genai
from langchain_text_splitters import RecursiveCharacterTextSplitter
from chromadb.utils import embedding_functions
from dotenv import load_dotenv
from groq import Groq

# Load environmental variables (.env) securely
load_dotenv()

# ====================================================
# 🔌 DUAL-LLM CLIENT INITIALIZATION & FALLBACK
# ====================================================
llm_provider = None
gemini_model = None
groq_client = None

# 1. Initialize Gemini Client
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if GEMINI_API_KEY and GEMINI_API_KEY != "YOUR_ACTUAL_GEMINI_API_KEY":
    try:
        genai.configure(api_key=GEMINI_API_KEY)
        # Configure the standard stable model
        gemini_model = genai.GenerativeModel("gemini-flash-latest")
        llm_provider = "gemini"
        print("🔌 Database Service: Successfully configured GEMINI engine.")
    except Exception as e:
        print(f"⚠️ Gemini configuration warning inside database.py: {e}")

# 2. Initialize Groq Client
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
if GROQ_API_KEY:
    try:
        groq_client = Groq(api_key=GROQ_API_KEY)
        # Set primary provider to Groq if Gemini failed to load
        if not llm_provider:
            llm_provider = "groq"
        print("🔌 Database Service: Successfully configured GROQ engine.")
    except Exception as e:
        print(f"⚠️ Groq configuration warning inside database.py: {e}")
            
# 3. Raise error only if both providers are completely missing
if not gemini_model and not groq_client:
    raise ValueError(
        "CRITICAL ERROR: Neither GEMINI_API_KEY nor GROQ_API_KEY environment variables are initialized."
    )

# ====================================================
# 🗄️ CHROMADB VECTOR DATABASE CONFIGURATION
# ====================================================

# Initialize ChromaDB persistent client
chroma_client = chromadb.PersistentClient(path="./chroma_db")

# Declare default Sentence Transformer embedding function (runs fast and completely offline!)
sentence_transformer_ef = embedding_functions.DefaultEmbeddingFunction()

# Assign the embedding function to the collection
collection = chroma_client.get_or_create_collection(
    name="platinum_knowledge_base_v3",
    embedding_function=sentence_transformer_ef
)


def initialize_and_index_knowledge_base():
    """Reads all PDFs, chunks them with optimized sizes, and stores them in ChromaDB."""
    pdf_dir = "./platinum_kb_docs"
    if not os.path.exists(pdf_dir):
        print(f"Directory {pdf_dir} not found. Please create it and add the PDFs.")
        return

    if collection.count() > 0:
        print(f"Knowledge base already contains {collection.count()} records. Skipping indexing.")
        return

    # 1000 chunk size with 200 overlap keeps packages and pricing cohesive in semantic space
    text_splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
    chunk_counter = 0

    for file_name in os.listdir(pdf_dir):
        if file_name.endswith(".pdf"):
            file_path = os.path.join(pdf_dir, file_name)
            print(f"Indexing file: {file_name}...")
            
            try:
                reader = PdfReader(file_path)
                full_text = ""
                for page in reader.pages:
                    extracted = page.extract_text()
                    if extracted:
                        full_text += extracted + "\n"

                chunks = text_splitter.split_text(full_text)
                for chunk in chunks:
                    collection.add(
                        documents=[chunk],
                        metadatas=[{"source": file_name}],
                        ids=[f"id_{file_name}_{chunk_counter}"]
                    )
                    chunk_counter += 1
            except Exception as e:
                print(f"Error reading or indexing {file_name}: {e}")

    print(f"Successfully indexed {chunk_counter} document segments into Vector Storage.")


def query_rag_pipeline(user_message: str) -> str:
    """
    Lightning-fast vector search. 
    Retrieves the raw matching document blocks directly from ChromaDB without calling 
    an LLM a redundant second time. This cuts database latency to nearly 0 seconds.
    """
    try:
        # Query ChromaDB for the top 5 most relevant document segments
        search_results = collection.query(query_texts=[user_message], n_results=5)
        
        retrieved_context = ""
        if search_results and search_results["documents"] and search_results["documents"][0]:
            retrieved_context = "\n\n".join(search_results["documents"][0])
            
        return retrieved_context
        
    except Exception as e:
        print(f"ChromaDB retrieval exception: {e}")
        return ""