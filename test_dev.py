import os
from typesafe_sdk import TypeSafeClient, Noul, Choice, Score

def test_typesafe_connection():
    # Verify that the environment variable is present
    if not os.getenv("TYPESAFE_API_KEY"):
        print("❌ Error: TYPESAFE_API_KEY environment variable is not set.")
        return

    print("🔌 Connecting to TypeSafe API (Jev model)...")

    try:
        # Initialize the client (automatically reads TYPESAFE_API_KEY)
        with TypeSafeClient() as client:
            
            # Send a sample test state and ask Jev to evaluate it using various primitives
            response = client.system_one(
                state={
                    "ticket": "I was double-charged for my subscription this month. Please refund it ASAP!"
                },
                questions={
                    # Noul: Evaluates a true/false condition (returns probability)
                    "is_billing": Noul(
                        instructions="Is this request strictly related to a billing or payment issue?"
                    ),
                    
                    # Choice: Selects between multiple options
                    "tone": Choice(
                        instructions="What is the customer's emotional tone?",
                        criteria={
                            "calm": None,
                            "frustrated": None,
                            "angry": None
                        },
                    ),
                    
                    # Score: Ranks the state against ordered criteria
                    "urgency": Score(
                        instructions="How urgent is this customer request?",
                        criteria=["low priority", "moderate", "critical/immediate"]
                    ),
                },
            )

            print("\n✅ Success! Connected to TypeSafe API.")
            print(f"Model used: {response.model}\n")
            
            # Print out the structured results
            print("--- Evaluation Results ---")
            print(f"Billing Match Probability : {response.nouls['is_billing'].noul:.2f}")
            print(f"Detected Tone             : {response.choices['tone'].choice}")
            print(f"Urgency Level Score       : {response.scores['urgency'].score}")

    except Exception as e:
        print(f"\n❌ API Test Failed: {e}")

if __name__ == "__main__":
    test_typesafe_connection()