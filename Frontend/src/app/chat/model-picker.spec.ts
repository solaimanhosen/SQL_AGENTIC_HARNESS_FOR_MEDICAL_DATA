import { catalogFixture } from '../testing/fixtures';
import { priceText } from './model-picker';

describe('priceText', () => {
  it('gives the base prices per million tokens', () => {
    const [opus, haiku] = catalogFixture().models;
    expect(priceText(opus)).toBe('$5 / $25 per million tokens');
    expect(priceText(haiku)).toBe('$0.10 / $0.50 per million tokens');
  });

  it('says a self-hosted model has no per-token charge, rather than "$0.00"', () => {
    const local = {
      ...catalogFixture().models[1],
      id: 'qwen3.8-27b-local',
      label: 'Qwen3.8 27B (self-hosted)',
      input_price: 0,
      output_price: 0,
      self_hosted: true,
    };
    expect(priceText(local)).toBe('Self-hosted · no per-token charge');
  });
});
