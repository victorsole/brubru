// frontend/src/components/carousel/carousel_section.tsx
import { useState } from 'react';
import './carousel_section.css';

const CAROUSEL_MESSAGES: Record<string, string> = {
  'beresol_bear_pandora.webp': 'For those who opened the Pandora crypto-box.',
  'brubru_mainlogo.webp': 'Meet Brubru, Your AI-powered EU policy assistant. Navigate the EU Bubble with confidence.',
  'beresol_lito_electricity.webp': 'For those who work on energy.',
  'beresol_lito_housing_crisis.webp': 'For those worried about the rampant housing crisis.',
  'brubru_amendator.webp': 'Draft Perfect Amendments. Our AI helps you craft legislative amendments that follow official formatting and best practices.',
  'beresol_lito_robottoys.webp': 'For those playing with the new AI toys.',
  'beresol_lito_ursi.webp': 'For those who want to monitor EU policies and laws easily.',
  'brubru_profile.webp': 'Your Personal EU Profile. Track your interests, saved searches, and stay updated on what matters to you.',
  'beresol_lito_ursi_robots.webp': 'For those who want to know how Europe legislates AI.',
  'beresol_pixar.webp': 'Beresol the Bear will always be there for you.',
  'brubru_purple.webp': 'Manage All Your EU Bubble Projects.',
  'cat_boxes.webp': 'For those like Lito, trying to understand the EU\'s 28,000+ laws.',
  'lito_beresol_drones.webp': 'For those who will have to comply with the new EU defence policy.',
};

const CAROUSEL_IMAGES = [
  'beresol_bear_pandora.webp',
  'brubru_mainlogo.webp',
  'beresol_lito_electricity.webp',
  'beresol_lito_housing_crisis.webp',
  'brubru_amendator.webp',
  'beresol_lito_robottoys.webp',
  'beresol_lito_ursi.webp',
  'brubru_profile.webp',
  'beresol_lito_ursi_robots.webp',
  'beresol_pixar.webp',
  'brubru_purple.webp',
  'cat_boxes.webp',
  'lito_beresol_drones.webp',
];

export const CarouselSection = () => {
  const [flippedCards, setFlippedCards] = useState<Set<number>>(new Set());

  // Duplicate the images 3 times for seamless loop
  const duplicatedImages = [...CAROUSEL_IMAGES, ...CAROUSEL_IMAGES, ...CAROUSEL_IMAGES];

  const handleCardClick = (index: number) => {
    const newFlipped = new Set(flippedCards);
    if (newFlipped.has(index)) {
      newFlipped.delete(index);
    } else {
      newFlipped.add(index);
      // Auto flip back after 6 seconds
      setTimeout(() => {
        setFlippedCards(prev => {
          const updated = new Set(prev);
          updated.delete(index);
          return updated;
        });
      }, 6000);
    }
    setFlippedCards(newFlipped);
  };

  return (
    <section className="carousel">
      <div className="carousel__container">
        <div className="carousel__track">
          {duplicatedImages.map((image, index) => (
            <div
              key={`${image}-${index}`}
              className={`carousel__card ${flippedCards.has(index) ? 'carousel__card--flipped' : ''}`}
              onClick={() => handleCardClick(index)}
            >
              <div className="carousel__card-inner">
                {/* Front - Image */}
                <div className="carousel__card-front">
                  <img
                    src={`/assets/carousel/${image}`}
                    alt={CAROUSEL_MESSAGES[image]}
                    loading="lazy"
                    className="carousel__image"
                  />
                </div>
                {/* Back - Text */}
                <div className="carousel__card-back">
                  <p className="carousel__message">{CAROUSEL_MESSAGES[image]}</p>
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
};
