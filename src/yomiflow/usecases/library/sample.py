"""A short book to look around with before adding one's own.

Only the English source: YomiFlow shows no translation that no model made. The story was written for
this project (its license is the repository's), so it may be shipped, exported and shown. It has
what a light novel asks of a translator: two people whose way of addressing each other changes, a
letter, a scene break, and a chapter title that comes back in the text.
"""

from __future__ import annotations

from pathlib import Path

from yomiflow.content.formats.txt import TxtChapter, write_epub

TITLE = "The Lamp Shop at Low Tide"

CHAPTERS = (
    TxtChapter(
        "Chapter 1: The Lamp Shop",
        [
            "The lamp shop stood at the very end of the pier, where no sensible person would put "
            "a shop.",
            "Mira Arden read the card in the window twice. Help wanted. Must not be afraid of the "
            "dark. She had walked four hours from the station with one suitcase and a wet left "
            "shoe, and the dark was the least of her worries.",
            "The bell over the door did not ring. It coughed.",
            "“We are closed,” said a voice from behind a mountain of glass.",
            "“The door was open, sir.”",
            "“The door is always open. The shop is closed.” An old man rose from behind the "
            "lamps. He had a white beard, round glasses, and a screwdriver behind each ear. “You "
            "are dripping on my floor, miss.”",
            "“I am here about the card in the window.” Mira bowed, too low, and the suitcase "
            "swung round and hit the counter. One lamp trembled. She caught it with both hands. "
            "“I am so sorry, sir!”",
            "The old man looked at the lamp. Then he looked at her hands.",
            "“Name?”",
            "“Mira Arden, sir. I am seventeen. I can sweep, I can count, and I can cook three "
            "things.”",
            "“Which three?”",
            "“Soup,” said Mira. She thought about it. “Mostly soup.”",
            "Something moved under the white beard. It might have been a smile, a long time ago.",
            "“Tobias Fenn,” he said. “You will call me Mr. Fenn. You will sleep in the attic, you "
            "will not touch the blue lamp, and you will tell me at once if the sea stops making a "
            "noise. Is that clear, Miss Arden?”",
            "“Yes, Mr. Fenn.” She waited a moment. “Why would the sea stop making a noise?”",
            "“Soup,” said Mr. Fenn, “would be a good start.”",
            "",
            "By the end of the first week Mira knew every lamp by name. By the end of the second "
            "she knew that people did not come to buy them. They came to have them lit.",
            "“My brother is late,” a fisherman would say, turning his cap in his hands. And Mr. "
            "Fenn would light a small green lamp and set it in the window, and say nothing, and "
            "ask for no money.",
            "The brother always came home.",
            "Nobody ever asked about the blue lamp. It stood alone on the highest shelf, clean "
            "and cold, and Mr. Fenn wiped it every evening as if it were made of ice.",
        ],
    ),
    TxtChapter(
        "Chapter 2: Low Tide",
        [
            "On the last night of autumn, the sea stopped making a noise.",
            "Mira sat up in the dark. No waves. No gulls. Not even the old pier complaining. She "
            "ran down the stairs in her socks.",
            "“Mr. Fenn! Mr. Fenn, it stopped!”",
            "He was already at the window. Outside, the water had gone. The harbor lay open under "
            "the moon, black and shining, and the boats leaned on their sides like sleeping cows.",
            "“Low tide,” he said quietly. “The lowest one in thirty years. The last time it was "
            "this low, my daughter walked out to look for shells.”",
            "Mira did not say anything. She looked at the highest shelf.",
            "“I lit it every night for a year,” said Mr. Fenn. “Then I was afraid to. As long as I "
            "do not light it, you see, I do not have to know.” His hands shook. “I am a foolish "
            "old man, Miss Arden.”",
            "“No, sir,” said Mira. She dragged the ladder across the floor, climbed up, and took "
            "down the blue lamp with both hands. “You are only waiting. Waiting is not foolish. "
            "But nobody should have to do it alone.”",
            "He looked at her for a long time. Then he struck a match.",
            "The flame came up small and blue. It leaned to one side, though there was no wind, "
            "and it pointed at the door.",
            "",
            "Under the pier, where the water had hidden it, stood an iron box. Inside, wrapped in "
            "oilcloth, was a letter.",
            "Dear Papa, it said. The captain says the storm will hold us in the north until "
            "spring, and after that he has asked me to marry him. I have said yes. I will put "
            "this where you always look for my shells. Please do not be angry. Please leave a "
            "light on.",
            "Mr. Fenn read it three times. The first time he laughed. The second time he had to "
            "sit down on the wet sand.",
            "“Thirty years,” he said. “She thought I had read it. She thought I did not answer.”",
            "“There is an address,” said Mira.",
            "Far out, very softly, the sea began to breathe again.",
            "“We must hurry, sir. The water is coming back.”",
            "“Tobias,” said the old man. He folded the letter, put it inside his coat, and gave "
            "her his arm. “I think you had better call me Tobias, my dear. And I have been "
            "wondering, Mira. Do you suppose you could teach me the soup?”",
            "Mira laughed so hard that she nearly dropped the lamp.",
            "“Only if you teach me the blue one, Tobias.”",
            "They walked back along the pier together. In the window of the lamp shop, for the "
            "first time in thirty years, somebody had left a light on.",
        ],
    ),
)


def write_sample(folder: Path) -> Path:
    """The book as an EPUB; the same bytes every time, so a second copy is recognised."""
    return write_epub(folder / f"{TITLE}.epub", list(CHAPTERS), title=TITLE)
